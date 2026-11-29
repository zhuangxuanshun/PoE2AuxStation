"""用 Python ``wave`` 动态合成三音阶金铃提示音，内存播放（不落盘）。

为什么要自己合成：
  * 绿色版不想带二进制音频资源；
  * 音量要能 0~100% 连续调节 —— 直接在波形幅度上调，比依赖系统混音器可靠；
  * 「穿透感」靠的是频率选择与包络：金铃用高频三音阶 + 快速衰减，
    在游戏 BGM/技能音效里仍然能被听出来。

播放用 winsound 的 ``SND_MEMORY | SND_ASYNC``，直接喂内存里的 WAV 字节，
不阻塞调用线程、不产生临时文件。
"""

from __future__ import annotations

import io
import math
import struct
import sys
import threading
import time
import wave
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from ..core.logging_setup import get_logger

log = get_logger(__name__)

IS_WINDOWS = sys.platform.startswith("win")

SAMPLE_RATE = 44100
CHANNELS = 1
SAMPLE_WIDTH = 2  # 16-bit
_MAX_AMP = 32767


@dataclass(frozen=True)
class ToneSpec:
    """单个音的参数。"""

    freq: float
    duration: float
    delay: float = 0.0
    """相对整段开始的起始时间（秒），用于做出「叮-咚-铃」的三音阶。"""

    amplitude: float = 1.0
    decay: float = 6.0
    """指数衰减速率 —— 越大越像金属敲击。"""

    harmonics: tuple[tuple[float, float], ...] = ((2.0, 0.32), (3.0, 0.14), (4.76, 0.08))
    """泛音：(频率倍数, 相对强度)。4.76 倍这类非整数倍泛音是金属音色的关键。"""


#: 三种音效风格
SOUND_STYLES: dict[str, tuple[ToneSpec, ...]] = {
    # 三音阶金铃：C6 - E6 - G6 上行琶音，带金属泛音
    "gold_bell": (
        ToneSpec(freq=1046.50, duration=0.42, delay=0.00, amplitude=0.95, decay=7.0),
        ToneSpec(freq=1318.51, duration=0.42, delay=0.09, amplitude=0.88, decay=7.0),
        ToneSpec(freq=1567.98, duration=0.60, delay=0.18, amplitude=1.00, decay=5.2),
    ),
    # 纯三和弦：同时发声，更柔和
    "triad": (
        ToneSpec(freq=880.00, duration=0.50, delay=0.0, amplitude=0.70, decay=4.0, harmonics=((2.0, 0.2),)),
        ToneSpec(freq=1108.73, duration=0.50, delay=0.0, amplitude=0.62, decay=4.0, harmonics=((2.0, 0.2),)),
        ToneSpec(freq=1318.51, duration=0.50, delay=0.0, amplitude=0.58, decay=4.0, harmonics=((2.0, 0.2),)),
    ),
    # 轻柔：单音 + 慢衰减
    "soft": (
        ToneSpec(
            freq=783.99, duration=0.55, delay=0.0, amplitude=0.60, decay=3.0,
            harmonics=((2.0, 0.12),),
        ),
    ),
}


def _render_samples(tones: tuple[ToneSpec, ...], volume: float) -> bytes:
    """把若干 ToneSpec 混合渲染为 16-bit PCM。"""
    volume = max(0.0, min(1.0, volume))
    if volume <= 0.0:
        # 静音就是静音：不产生任何波形，调用方据此跳过播放
        return b""
    total = max((t.delay + t.duration) for t in tones)
    frames = int(SAMPLE_RATE * (total + 0.05))
    buffer = [0.0] * frames

    for tone in tones:
        start = int(tone.delay * SAMPLE_RATE)
        length = int(tone.duration * SAMPLE_RATE)
        for i in range(length):
            idx = start + i
            if idx >= frames:
                break
            t = i / SAMPLE_RATE
            # 指数衰减包络 + 2ms 淡入（消除起始爆音）
            env = math.exp(-tone.decay * t)
            attack = min(1.0, t / 0.002) if t < 0.002 else 1.0
            value = math.sin(2.0 * math.pi * tone.freq * t)
            for mult, level in tone.harmonics:
                value += level * math.sin(2.0 * math.pi * tone.freq * mult * t)
            buffer[idx] += value * env * attack * tone.amplitude

    # 归一化后再应用音量，避免泛音叠加导致削波失真
    peak = max((abs(v) for v in buffer), default=0.0)
    if peak <= 0:
        return b""
    scale = (_MAX_AMP * 0.92 * volume) / peak

    out = bytearray()
    for value in buffer:
        sample = int(max(-_MAX_AMP, min(_MAX_AMP, value * scale)))
        out += struct.pack("<h", sample)
    return bytes(out)


@lru_cache(maxsize=24)
def build_wav(style: str = "gold_bell", volume_pct: int = 70) -> bytes:
    """生成完整 WAV 字节（带缓存，相同参数只算一次）。"""
    tones = SOUND_STYLES.get(style) or SOUND_STYLES["gold_bell"]
    pcm = _render_samples(tones, max(0, min(100, volume_pct)) / 100.0)
    if not pcm:
        return b""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(CHANNELS)
        wf.setsampwidth(SAMPLE_WIDTH)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(pcm)
    return buf.getvalue()


class SoundPlayer:
    """提示音播放器（含节流，防止命中刷屏时炸耳）。"""

    def __init__(self, *, throttle_seconds: float = 2.0) -> None:
        self.throttle = max(0.0, throttle_seconds)
        self._last_played = 0.0
        self._lock = threading.Lock()
        self._warned = False

    def configure(self, throttle_seconds: float) -> None:
        self.throttle = max(0.0, throttle_seconds)

    def play(
        self,
        *,
        style: str = "gold_bell",
        volume: int = 70,
        force: bool = False,
    ) -> dict[str, Any]:
        """异步播放。volume=0 时直接跳过。"""
        if volume <= 0:
            return {"played": False, "reason": "音量为 0"}

        now = time.time()
        with self._lock:
            if not force and self.throttle and now - self._last_played < self.throttle:
                return {"played": False, "reason": "节流中"}
            self._last_played = now

        data = build_wav(style, volume)
        if not data:
            return {"played": False, "reason": "波形合成失败"}

        if IS_WINDOWS:
            return self._play_windows(data)
        return self._play_fallback(data, style, volume)

    def _play_windows(self, data: bytes) -> dict[str, Any]:
        try:
            import winsound  # type: ignore

            # SND_MEMORY：直接播内存里的 WAV；SND_ASYNC：不阻塞
            winsound.PlaySound(data, winsound.SND_MEMORY | winsound.SND_ASYNC)
            return {"played": True, "backend": "winsound"}
        except Exception as exc:
            if not self._warned:
                log.warning("winsound 播放失败：%s", exc)
                self._warned = True
            return {"played": False, "reason": str(exc)}

    def _play_fallback(self, data: bytes, style: str, volume: int) -> dict[str, Any]:
        """非 Windows 平台：写临时文件交给系统播放器（仅开发期用）。"""
        if sys.platform != "darwin":
            return {"played": False, "reason": "当前平台无内置播放后端"}
        try:
            import subprocess
            import tempfile

            with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as fh:
                fh.write(data)
                path = fh.name
            subprocess.Popen(
                ["afplay", path],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return {"played": True, "backend": "afplay"}
        except Exception as exc:
            return {"played": False, "reason": str(exc)}

    def preview(self, style: str, volume: int) -> dict[str, Any]:
        """界面「试听」按钮：忽略节流。"""
        return self.play(style=style, volume=volume, force=True)


def wav_info(style: str = "gold_bell", volume: int = 70) -> dict[str, Any]:
    """给界面展示的音效参数。"""
    tones = SOUND_STYLES.get(style) or SOUND_STYLES["gold_bell"]
    data = build_wav(style, volume)
    return {
        "style": style,
        "volume": volume,
        "tones": [
            {"freq": round(t.freq, 2), "duration": t.duration, "delay": t.delay} for t in tones
        ],
        "duration": round(max(t.delay + t.duration for t in tones), 3),
        "bytes": len(data),
        "sample_rate": SAMPLE_RATE,
        "styles": sorted(SOUND_STYLES),
    }
