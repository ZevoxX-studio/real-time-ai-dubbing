"""FFmpeg/ffprobe: длительность, loudnorm, atempo ≤ 1.30, сборка и mux."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from pathlib import Path

from app.core.config import settings
from app.core.logging import get_logger

log = get_logger(__name__)


class AudioError(RuntimeError):
    """Ошибка обработки аудио/видео через FFmpeg."""


@dataclass(frozen=True, slots=True)
class LoudnormStats:
    """Параметры двухпроходного loudnorm."""

    input_i: float
    input_tp: float
    input_lra: float
    input_thresh: float
    target_offset: float


@dataclass(frozen=True, slots=True)
class FitResult:
    """Итог подгонки сегмента под окно."""

    path: Path
    original_duration: float
    final_duration: float
    atempo: float


class AudioService:
    """Обёртка над ffmpeg/ffprobe."""

    def __init__(self) -> None:
        self._ffmpeg = "ffmpeg"
        self._ffprobe = "ffprobe"

    async def _run(self, args: list[str], *, ctx: str) -> tuple[str, str]:
        """Запускает процесс и возвращает (stdout, stderr); ошибка → AudioError."""
        proc = await asyncio.create_subprocess_exec(
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout_b, stderr_b = await proc.communicate()
        stdout = stdout_b.decode("utf-8", "replace")
        stderr = stderr_b.decode("utf-8", "replace")

        if proc.returncode != 0:
            log.error(
                "audio.command.failed", ctx=ctx, code=proc.returncode, stderr=stderr[-800:]
            )
            raise AudioError(f"{ctx}: {stderr.strip()[-500:] or 'неизвестная ошибка'}")
        return stdout, stderr

    async def probe_duration(self, path: Path) -> float:
        """Длительность медиафайла в секундах через ffprobe."""
        if not path.exists():
            raise AudioError(f"Файл не найден: {path}")
        stdout, _ = await self._run(
            [
                self._ffprobe,
                "-v", "error",
                "-show_entries", "format=duration",
                "-of", "json",
                str(path),
            ],
            ctx=f"ffprobe duration {path.name}",
        )
        try:
            data = json.loads(stdout)
            return float(data["format"]["duration"])
        except (KeyError, TypeError, ValueError) as exc:
            raise AudioError(f"Не удалось определить длительность {path.name}") from exc

    async def extract_audio(self, video_path: Path, out_path: Path) -> Path:
        """Извлекает аудиодорожку из видео в m4a (aac 192k)."""
        out_path.parent.mkdir(parents=True, exist_ok=True)
        await self._run(
            [
                self._ffmpeg, "-y", "-i", str(video_path),
                "-vn", "-c:a", "aac", "-b:a", "192k",
                str(out_path),
            ],
            ctx=f"extract audio {video_path.name}",
        )
        return out_path

    @staticmethod
    def _parse_loudnorm(stderr: str) -> LoudnormStats:
        """Вытаскивает JSON-блок loudnorm из stderr первого прохода."""
        start = stderr.rfind("{")
        end = stderr.rfind("}")
        if start == -1 or end == -1 or end <= start:
            raise AudioError("loudnorm: не найден блок измерений в выводе ffmpeg")
        try:
            data = json.loads(stderr[start : end + 1])
            return LoudnormStats(
                input_i=float(data["input_i"]),
                input_tp=float(data["input_tp"]),
                input_lra=float(data["input_lra"]),
                input_thresh=float(data["input_thresh"]),
                target_offset=float(data.get("target_offset", 0.0)),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise AudioError("loudnorm: некорректный блок измерений") from exc

    async def normalize_loudness(self, src: Path, dst: Path) -> Path:
        """Двухпроходный loudnorm до EBU R128."""
        dst.parent.mkdir(parents=True, exist_ok=True)
        measure_args = [
            self._ffmpeg, "-hide_banner", "-i", str(src),
            "-af", (
                f"loudnorm=I={settings.loudnorm_i}:"
                f"TP={settings.loudnorm_tp}:"
                f"LRA={settings.loudnorm_lra}:print_format=json"
            ),
            "-f", "null", "-",
        ]
        _, stderr = await self._run(measure_args, ctx=f"loudnorm measure {src.name}")
        stats = self._parse_loudnorm(stderr)

        apply_filter = (
            f"loudnorm=I={settings.loudnorm_i}:"
            f"TP={settings.loudnorm_tp}:"
            f"LRA={settings.loudnorm_lra}:"
            f"measured_I={stats.input_i}:"
            f"measured_TP={stats.input_tp}:"
            f"measured_LRA={stats.input_lra}:"
            f"measured_thresh={stats.input_thresh}:"
            f"offset={stats.target_offset}:"
            f"linear=true:print_format=summary"
        )
        await self._run(
            [
                self._ffmpeg, "-y", "-i", str(src),
                "-af", apply_filter,
                "-ar", str(settings.tts_sample_rate),
                "-c:a", "libmp3lame", "-b:a", "192k",
                str(dst),
            ],
            ctx=f"loudnorm apply {src.name}",
        )
        return dst

    @staticmethod
    def compute_atempo(current_duration: float, target_duration: float) -> float:
        """Коэффициент atempo: >1 ускоряет; строго ≤ ATEMPO_MAX_RATE."""
        if current_duration <= 0 or target_duration <= 0:
            return 1.0
        ratio = current_duration / target_duration
        if ratio <= settings.atempo_min_rate:
            return 1.0
        return min(ratio, settings.atempo_max_rate)

    async def fit_to_window(
        self,
        src: Path,
        dst: Path,
        target_duration: float,
        *,
        start_pad: float = 0.0,
        end_pad: float = 0.0,
    ) -> FitResult:
        """Ускоряет фразу до окна через atempo без изменения высоты голоса."""
        dst.parent.mkdir(parents=True, exist_ok=True)
        original = await self.probe_duration(src)

        pad_filters: list[str] = []
        if start_pad > 0:
            pad_filters.append(f"adelay={int(start_pad * 1000)}:all=1")
        if end_pad > 0:
            pad_filters.append(f"apad=pad_dur={end_pad:.3f}")

        atempo = self.compute_atempo(original, target_duration)

        filters: list[str] = []
        if atempo > 1.001:
            filters.append(f"atempo={atempo:.4f}")
        filters.extend(pad_filters)
        filter_chain = ",".join(filters) if filters else "anull"

        await self._run(
            [
                self._ffmpeg, "-y", "-i", str(src),
                "-af", filter_chain,
                "-ar", str(settings.tts_sample_rate),
                "-c:a", "libmp3lame", "-b:a", "192k",
                str(dst),
            ],
            ctx=f"fit tempo {src.name}",
        )

        final_duration = await self.probe_duration(dst)
        result = FitResult(
            path=dst,
            original_duration=original,
            final_duration=final_duration,
            atempo=atempo,
        )
        log.info(
            "audio.fit.ok",
            file=src.name,
            original=round(original, 3),
            target=round(target_duration, 3),
            atempo=round(atempo, 3),
            final=round(final_duration, 3),
        )
        return result

    async def concat_segments(
        self,
        segment_files: list[Path],
        output_path: Path,
        *,
        list_file_dir: Path | None = None,
    ) -> Path:
        """Склеивает сегменты подряд (без пауз) через concat-демультиплексор."""
        if not segment_files:
            raise AudioError("Нет сегментов для склейки")

        work_dir = list_file_dir or segment_files[0].parent
        work_dir.mkdir(parents=True, exist_ok=True)

        list_file = work_dir / "concat_list.txt"
        lines = [
            f"file '{str(path).replace(chr(39), chr(39) + chr(92) + chr(39) + chr(39))}'"
            for path in segment_files
        ]
        await asyncio.to_thread(list_file.write_text, "\n".join(lines) + "\n", "utf-8")

        output_path.parent.mkdir(parents=True, exist_ok=True)
        await self._run(
            [
                self._ffmpeg, "-y",
                "-f", "concat", "-safe", "0", "-i", str(list_file),
                "-ar", str(settings.tts_sample_rate),
                "-c:a", "libmp3lame", "-b:a", "192k",
                str(output_path),
            ],
            ctx="concat segments",
        )
        return output_path

    async def build_timed_track(
        self,
        segments: list[tuple[float, float, Path]],
        output_path: Path,
        total_duration: float,
    ) -> Path:
        """Собирает единую дорожку, расставляя чанки по start_time (adelay+amix)."""
        if not segments:
            raise AudioError("Нет сегментов для сборки дорожки")
        if total_duration <= 0:
            raise AudioError("Длительность ролика должна быть положительной")

        output_path.parent.mkdir(parents=True, exist_ok=True)

        args: list[str] = [self._ffmpeg, "-y"]
        for _, _, path in segments:
            args += ["-i", str(path)]

        silence_idx = len(segments)
        args += [
            "-f", "lavfi",
            "-t", f"{total_duration:.3f}",
            "-i", f"anullsrc=r={settings.tts_sample_rate}:cl=mono",
        ]

        filter_parts: list[str] = []
        mix_labels: list[str] = []
        for idx, (start, _end, _path) in enumerate(segments):
            delay_ms = max(0, int(round(start * 1000)))
            label = f"s{idx}"
            filter_parts.append(
                f"[{idx}:a]aresample={settings.tts_sample_rate},"
                f"adelay={delay_ms}:all=1[{label}]"
            )
            mix_labels.append(f"[{label}]")

        filter_parts.append(f"[{silence_idx}:a]volume=0[base]")
        mix_labels.append("[base]")

        filter_complex = (
            ";".join(filter_parts)
            + ";"
            + "".join(mix_labels)
            + f"amix=inputs={len(mix_labels)}:duration=first:"
            + "dropout_transition=0:normalize=0[out]"
        )

        args += [
            "-filter_complex", filter_complex,
            "-map", "[out]",
            "-ar", str(settings.tts_sample_rate),
            "-c:a", "libmp3lame", "-b:a", "192k",
            str(output_path),
        ]
        await self._run(args, ctx="build timed track")
        return output_path

    async def mux_video_with_dub(
        self,
        video_path: Path,
        dub_track: Path,
        output_path: Path,
        *,
        original_volume: float = 0.15,
        dub_volume: float = 1.0,
    ) -> Path:
        """Склеивает видео с русской дорожкой, оригинал приглушается."""
        output_path.parent.mkdir(parents=True, exist_ok=True)

        filter_complex = (
            f"[0:a]volume={original_volume:.3f}[orig];"
            f"[1:a]volume={dub_volume:.3f}[dub];"
            "[orig][dub]amix=inputs=2:duration=first:"
            "dropout_transition=0:normalize=0[aout]"
        )
        await self._run(
            [
                self._ffmpeg, "-y",
                "-i", str(video_path),
                "-i", str(dub_track),
                "-filter_complex", filter_complex,
                "-map", "0:v:0",
                "-map", "[aout]",
                "-c:v", "copy",
                "-c:a", "aac", "-b:a", "192k",
                "-shortest",
                "-movflags", "+faststart",
                str(output_path),
            ],
            ctx="mux video with dub",
        )
        return output_path

    async def export_mp3(self, track: Path, output_path: Path) -> Path:
        """Сохраняет копию дорожки в mp3 (для кнопки «Скачать MP3»)."""
        output_path.parent.mkdir(parents=True, exist_ok=True)
        await self._run(
            [
                self._ffmpeg, "-y", "-i", str(track),
                "-c:a", "libmp3lame", "-q:a", "2",
                str(output_path),
            ],
            ctx="export mp3",
        )
        return output_path

    @staticmethod
    def to_srt(segments: list[tuple[float, float, str]]) -> str:
        """Формирует SRT из списка (start, end, text)."""

        def fmt(seconds: float) -> str:
            ms_total = int(round(max(0.0, seconds) * 1000))
            h, rem = divmod(ms_total, 3_600_000)
            m, rem = divmod(rem, 60_000)
            s, ms = divmod(rem, 1000)
            return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"

        lines: list[str] = []
        for i, (start, end, text) in enumerate(segments, start=1):
            lines.append(str(i))
            lines.append(f"{fmt(start)} --> {fmt(end)}")
            lines.append(text.strip())
            lines.append("")
        return "\n".join(lines).rstrip() + "\n"

    async def export_srt(
        self,
        segments: list[tuple[float, float, str]],
        output_path: Path,
    ) -> Path:
        """Сохраняет SRT-файл на диск."""
        output_path.parent.mkdir(parents=True, exist_ok=True)
        content = self.to_srt(segments)
        await asyncio.to_thread(output_path.write_text, content, "utf-8")
        return output_path


audio_service = AudioService()
