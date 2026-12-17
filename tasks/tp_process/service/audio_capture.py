from __future__ import annotations

import logging
import queue
import threading
import time
from typing import Any, Callable

import numpy as np
import sounddevice as sd

from .device_config import resolve_device_candidates
from .models import DeviceConfig

logger = logging.getLogger(__name__)

AudioChunkHandler = Callable[[bytes], None]

TARGET_RATE = 16000
LEVEL_LOG_INTERVAL = 2.0
# RMS (int16) abaixo disso por vários intervalos seguidos = microfone mudo/errado.
SILENCE_RMS = 8.0
SILENCE_WARN_INTERVALS = 3


def _make_converter(
    src_rate: int,
    src_channels: int,
    dst_rate: int = TARGET_RATE,
) -> Callable[[bytes], bytes]:
    """Converte PCM int16 (qualquer rate/canais) para int16 mono em dst_rate."""
    if src_rate == dst_rate and src_channels == 1:
        return lambda raw: raw

    ratio = src_rate / dst_rate
    kernel_size = max(1, int(round(ratio))) if ratio > 1 else 1
    kernel = np.ones(kernel_size, dtype=np.float32) / kernel_size

    def convert(raw: bytes) -> bytes:
        samples = np.frombuffer(raw, dtype=np.int16)
        if src_channels > 1:
            usable = (len(samples) // src_channels) * src_channels
            samples = samples[:usable].reshape(-1, src_channels).mean(axis=1)
        samples = samples.astype(np.float32)
        if src_rate != dst_rate and len(samples):
            if kernel_size > 1:
                samples = np.convolve(samples, kernel, mode="same")
            n_out = int(len(samples) / ratio)
            if n_out <= 0:
                return b""
            samples = np.interp(
                np.arange(n_out) * ratio,
                np.arange(len(samples)),
                samples,
            )
        return np.clip(samples, -32768, 32767).astype(np.int16).tobytes()

    return convert


class AudioCapture:
    """Captura PCM int16 mono 16 kHz via sounddevice.

    O callback só enfileira; o processamento ASR roda em thread dedicada
    para não bloquear o PortAudio.
    """

    def __init__(self, on_chunk: AudioChunkHandler | None = None) -> None:
        self._on_chunk = on_chunk
        self._queue: queue.Queue[bytes | None] = queue.Queue(maxsize=64)
        self._stream: sd.RawInputStream | None = None
        self._lock = threading.Lock()
        self._running = False
        self._worker: threading.Thread | None = None
        self._last_rms: float | None = None

    @property
    def running(self) -> bool:
        return self._running

    @property
    def last_rms(self) -> float | None:
        return self._last_rms

    def start(self, config: DeviceConfig) -> None:
        with self._lock:
            if self._running:
                self._stop_unlocked()

            self._drain_queue()
            self._last_rms = None

            stream = None
            failures: list[str] = []
            info = None
            device = None
            rate = channels = blocksize = 0
            for index, candidate in enumerate(resolve_device_candidates(config)):
                device = candidate.id if candidate is not None else None
                try:
                    stream, rate, channels, blocksize = self._open_stream(
                        config, candidate, device
                    )
                except RuntimeError as error:
                    failures.append(str(error))
                    logger.warning("Dispositivo indisponível: %s", error)
                    continue
                info = candidate
                if index > 0:
                    logger.warning(
                        "Usando dispositivo alternativo device_id=%s (%s) — o "
                        "selecionado (%r) não abriu",
                        device,
                        candidate.name if candidate is not None else "default",
                        config.name,
                    )
                break

            if stream is None:
                raise RuntimeError(
                    failures[0]
                    if failures
                    else "Nenhum dispositivo de entrada de áudio disponível"
                )
            self._stream = stream

            self._running = True
            self._worker = threading.Thread(
                target=self._worker_loop,
                name="tp-audio-worker",
                daemon=True,
            )
            self._worker.start()
            logger.info(
                "Captura iniciada device_id=%s (%s) rate=%s channels=%s blocksize=%s",
                device,
                info.name if info is not None else "default",
                rate,
                channels,
                blocksize,
            )

    def _open_stream(
        self,
        config: DeviceConfig,
        info: Any,
        device: int | None,
    ) -> tuple[sd.RawInputStream, int, int, int]:
        target_rate = int(config.sample_rate or TARGET_RATE)
        if target_rate != TARGET_RATE:
            target_rate = TARGET_RATE

        native_channels = int(info.channels) if info is not None else 1
        native_rate = int(info.default_samplerate) if info is not None else 0
        hostapi = (info.hostapi or "") if info is not None else ""

        wanted_channels = max(1, int(config.channels or 1))
        rates = [target_rate]
        if native_rate and native_rate != target_rate:
            rates.append(native_rate)
        channel_options = [wanted_channels]
        if native_channels != wanted_channels:
            channel_options.append(native_channels)

        extra = None
        if "WASAPI" in hostapi.upper():
            try:
                extra = sd.WasapiSettings(auto_convert=True)
            except Exception:
                extra = None

        errors: list[str] = []
        for rate in rates:
            for channels in channel_options:
                convert = _make_converter(rate, channels, target_rate)
                blocksize = max(512, rate // 10)

                def callback(indata, frames, time_info, status) -> None:  # noqa: ANN001
                    if status:
                        logger.warning("sounddevice status: %s", status)
                    try:
                        chunk = convert(bytes(indata))
                    except Exception as error:  # noqa: BLE001
                        logger.warning("Falha ao converter áudio: %s", error)
                        return
                    if not chunk:
                        return
                    try:
                        self._queue.put_nowait(chunk)
                    except queue.Full:
                        try:
                            self._queue.get_nowait()
                        except queue.Empty:
                            pass
                        try:
                            self._queue.put_nowait(chunk)
                        except queue.Full:
                            pass

                try:
                    stream = sd.RawInputStream(
                        samplerate=rate,
                        blocksize=blocksize,
                        device=device,
                        dtype="int16",
                        channels=channels,
                        callback=callback,
                        extra_settings=extra,
                    )
                    stream.start()
                    return stream, rate, channels, blocksize
                except Exception as error:  # noqa: BLE001
                    errors.append(f"rate={rate} ch={channels}: {error}")
                    logger.debug("Tentativa de abertura falhou: %s", errors[-1])

        raise RuntimeError(
            f"Falha ao abrir dispositivo de áudio (device_id={device}, "
            f"name={config.name!r}): " + " | ".join(errors)
        )

    def _worker_loop(self) -> None:
        window_started = time.monotonic()
        sum_squares = 0.0
        sample_count = 0
        silent_intervals = 0

        while self._running:
            try:
                chunk = self._queue.get(timeout=0.25)
            except queue.Empty:
                continue
            if chunk is None:
                break

            samples = np.frombuffer(chunk, dtype=np.int16).astype(np.float32)
            if samples.size:
                sum_squares += float(np.dot(samples, samples))
                sample_count += samples.size

            now = time.monotonic()
            if now - window_started >= LEVEL_LOG_INTERVAL:
                rms = (sum_squares / sample_count) ** 0.5 if sample_count else 0.0
                self._last_rms = rms
                if rms < SILENCE_RMS:
                    silent_intervals += 1
                    if silent_intervals == SILENCE_WARN_INTERVALS:
                        logger.warning(
                            "Áudio praticamente mudo há %.0fs (rms=%.1f) — "
                            "verifique microfone/dispositivo selecionado",
                            silent_intervals * LEVEL_LOG_INTERVAL,
                            rms,
                        )
                else:
                    silent_intervals = 0
                logger.debug("Nível de áudio rms=%.1f", rms)
                window_started = now
                sum_squares = 0.0
                sample_count = 0

            handler = self._on_chunk
            if handler is None:
                continue
            try:
                handler(chunk)
            except Exception as error:
                logger.exception("Erro no handler de áudio: %s", error)

    def read(self, timeout: float = 0.25) -> bytes | None:
        try:
            item = self._queue.get(timeout=timeout)
        except queue.Empty:
            return None
        return item

    def stop(self) -> None:
        with self._lock:
            self._stop_unlocked()

    def _stop_unlocked(self) -> None:
        was_running = self._running
        self._running = False
        try:
            self._queue.put_nowait(None)
        except queue.Full:
            pass

        stream = self._stream
        self._stream = None
        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception as error:
                logger.warning("Erro ao parar captura: %s", error)

        worker = self._worker
        self._worker = None
        if (
            worker is not None
            and worker.is_alive()
            and threading.current_thread() is not worker
        ):
            worker.join(timeout=1.5)

        self._drain_queue()
        if was_running:
            logger.info("Captura parada")

    def _drain_queue(self) -> None:
        while True:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                break
