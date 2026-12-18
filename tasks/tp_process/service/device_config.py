from __future__ import annotations

import json
import logging
import os
import tempfile
from pathlib import Path

import sounddevice as sd

from common.paths import CONFIG_DIR

from .models import DeviceConfig, DeviceInfo

logger = logging.getLogger(__name__)

DEVICE_CONFIG_FILE = CONFIG_DIR / "config_device.json"
TARGET_SAMPLE_RATE = 16000


def _atomic_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        "w",
        encoding="utf-8",
        dir=path.parent,
        prefix=f".{path.stem}-",
        suffix=".tmp",
        delete=False,
    ) as temp_file:
        temp_file.write(content)
        temp_path = Path(temp_file.name)
    try:
        os.replace(temp_path, path)
    except OSError:
        temp_path.unlink(missing_ok=True)
        raise


PREFERRED_HOSTAPI = "MME"


def _normalize_name(name: str) -> str:
    return " ".join((name or "").lower().split())


def _names_match(a: str, b: str) -> bool:
    """Compara nomes tolerando truncamento do MME (31 caracteres)."""
    na, nb = _normalize_name(a), _normalize_name(b)
    if not na or not nb:
        return False
    return na == nb or na.startswith(nb) or nb.startswith(na)


def refresh_portaudio() -> None:
    """Força o PortAudio a reenumerar dispositivos (a lista é fixada no init).

    Usa a API privada do sounddevice; só chamar sem nenhum stream aberto.
    """
    try:
        sd._terminate()
        sd._initialize()
    except Exception as error:  # noqa: BLE001
        logger.warning("Falha ao reinicializar PortAudio: %s", error)


def _all_input_devices() -> list[DeviceInfo]:
    """Todos os dispositivos de entrada (todas as host APIs)."""
    devices: list[DeviceInfo] = []
    try:
        default_input = sd.default.device[0]
    except Exception:
        default_input = None

    try:
        hostapis = sd.query_hostapis()
    except Exception:
        hostapis = []

    for index, info in enumerate(sd.query_devices()):
        max_input = int(info.get("max_input_channels") or 0)
        if max_input <= 0:
            continue
        hostapi_index = info.get("hostapi")
        hostapi_name: str | None = None
        if isinstance(hostapi_index, int) and 0 <= hostapi_index < len(hostapis):
            hostapi_name = str(hostapis[hostapi_index].get("name") or "") or None
        devices.append(
            DeviceInfo(
                id=index,
                name=str(info.get("name") or f"Device {index}"),
                channels=max_input,
                default_samplerate=float(info.get("default_samplerate") or 0),
                is_default=index == default_input,
                hostapi=hostapi_name,
            )
        )
    return devices


def list_input_devices() -> list[DeviceInfo]:
    """Lista dispositivos para a UI.

    Só MME (quando existir): aceita 16 kHz/mono com conversão do Windows.
    WASAPI/WDM-KS falham com "Invalid sample rate"/"Invalid device" nesse formato.
    """
    devices = _all_input_devices()
    preferred = [d for d in devices if d.hostapi == PREFERRED_HOSTAPI]
    return preferred or devices


def resolve_device(config: DeviceConfig) -> DeviceInfo | None:
    """Resolve a config salva para um dispositivo atual.

    Índices do PortAudio mudam entre execuções (USB, drivers), então o nome é a
    identidade real; o id salvo só vale se ainda apontar para o mesmo nome.
    """
    devices = _all_input_devices()
    if not devices:
        return None

    if config.device_id is not None:
        by_id = next((d for d in devices if d.id == config.device_id), None)
        if by_id is not None and (
            config.name in ("", "default") or _names_match(by_id.name, config.name)
        ):
            return by_id

    if config.name and config.name != "default":
        matches = [d for d in devices if _names_match(d.name, config.name)]
        if matches:
            def rank(d: DeviceInfo) -> tuple[int, int]:
                same_api = 0 if config.hostapi and d.hostapi == config.hostapi else 1
                preferred = 0 if d.hostapi == PREFERRED_HOSTAPI else 1
                return (same_api, preferred)

            chosen = min(matches, key=rank)
            logger.warning(
                "Dispositivo salvo (id=%s name=%r) mudou de índice → usando id=%s (%s)",
                config.device_id,
                config.name,
                chosen.id,
                chosen.hostapi,
            )
            return chosen

    logger.warning(
        "Dispositivo salvo (id=%s name=%r) não encontrado — usando entrada padrão",
        config.device_id,
        config.name,
    )
    return None


def resolve_device_candidates(config: DeviceConfig) -> list[DeviceInfo | None]:
    """Candidatos em ordem de preferência para abrir a captura.

    1) dispositivo resolvido; 2) mesmo nome em outras host APIs (MME primeiro);
    3) entrada padrão do sistema; None no fim = deixar o PortAudio escolher.
    """
    candidates: list[DeviceInfo | None] = []
    seen: set[int] = set()

    def add(info: DeviceInfo | None) -> None:
        if info is None:
            if None not in candidates:
                candidates.append(None)
            return
        if info.id not in seen:
            seen.add(info.id)
            candidates.append(info)

    primary = resolve_device(config)
    add(primary)

    devices = _all_input_devices()
    if config.name and config.name != "default":
        same_name = [d for d in devices if _names_match(d.name, config.name)]
        same_name.sort(key=lambda d: 0 if d.hostapi == PREFERRED_HOSTAPI else 1)
        for info in same_name:
            add(info)

    preferred = [d for d in devices if d.hostapi == PREFERRED_HOSTAPI] or devices
    add(next((d for d in preferred if d.is_default), None) if preferred else None)
    add(None)
    return candidates


def resolve_default_config() -> DeviceConfig:
    devices = list_input_devices()
    default = next((d for d in devices if d.is_default), None)
    if default is None and devices:
        # Default do sistema pode estar em outra host API: casa pelo nome.
        all_default = next((d for d in _all_input_devices() if d.is_default), None)
        if all_default is not None:
            default = next(
                (d for d in devices if _names_match(d.name, all_default.name)), None
            )
    if default is None and devices:
        default = devices[0]
    if default is None:
        return DeviceConfig(
            device_id=None,
            name="default",
            sample_rate=TARGET_SAMPLE_RATE,
            channels=1,
        )
    return DeviceConfig(
        device_id=default.id,
        name=default.name,
        hostapi=default.hostapi,
        sample_rate=TARGET_SAMPLE_RATE,
        channels=1,
    )


def load_device_config() -> DeviceConfig:
    if not DEVICE_CONFIG_FILE.exists():
        config = resolve_default_config()
        save_device_config(config)
        logger.info(
            "Config de áudio criada em %s (device_id=%s)",
            DEVICE_CONFIG_FILE,
            config.device_id,
        )
        return config

    try:
        raw = json.loads(DEVICE_CONFIG_FILE.read_text(encoding="utf-8"))
        return DeviceConfig.model_validate(raw)
    except Exception as error:
        logger.warning("Falha ao ler %s: %s — regenerando", DEVICE_CONFIG_FILE, error)
        config = resolve_default_config()
        save_device_config(config)
        return config


def save_device_config(config: DeviceConfig) -> DeviceConfig:
    _atomic_write(
        DEVICE_CONFIG_FILE,
        json.dumps(config.model_dump(), ensure_ascii=False, indent=2),
    )
    logger.info(
        "Config de áudio salva: device_id=%s name=%r",
        config.device_id,
        config.name,
    )
    return config


def select_device(device_id: int | None) -> DeviceConfig:
    if device_id is None:
        config = resolve_default_config()
        return save_device_config(config)

    devices = {d.id: d for d in _all_input_devices()}
    info = devices.get(device_id)
    if info is None:
        raise ValueError(f"Dispositivo de entrada {device_id} não encontrado")

    config = DeviceConfig(
        device_id=info.id,
        name=info.name,
        hostapi=info.hostapi,
        sample_rate=TARGET_SAMPLE_RATE,
        channels=1,
    )
    return save_device_config(config)


def ensure_device_config() -> DeviceConfig:
    return load_device_config()
