"""Language-aware TTS engine chains with an in-memory synthesized-clip cache."""
from __future__ import annotations

import logging
import shlex
import shutil
import subprocess
import threading
from collections import OrderedDict

import numpy as np

from app.services.audio_service import EspeakTTS, TTSUnavailable, parse_wav_bytes, resample

log = logging.getLogger("tts_router")


class CommandTTS:
    """Run a configured WAV-producing command without a shell or temporary files.

    Use ``{text}`` in the command template to pass text as an argument; otherwise
    UTF-8 text is sent through stdin. WAV output is read from stdout.
    """

    name = "command"

    def __init__(self, command_template, sample_rate: int = 22050, timeout_s: float = 30):
        if isinstance(command_template, str):
            command_template = shlex.split(command_template)
        if not command_template or not all(isinstance(part, str) for part in command_template):
            raise ValueError("command_template must be a non-empty string or string list")
        self.command_template = tuple(command_template)
        self.sample_rate = int(sample_rate)
        self.timeout_s = float(timeout_s)
        self.available = bool(shutil.which(self.command_template[0]) or
                              self.command_template[0].startswith("/"))

    def synthesize(self, text: str, voice: str = "en", speed: int = 160):
        command = [part.replace("{text}", text).replace("{voice}", voice)
                   .replace("{speed}", str(speed)) for part in self.command_template]
        stdin = None if any("{text}" in part for part in self.command_template) else text.encode("utf-8")
        try:
            result = subprocess.run(command, input=stdin, capture_output=True,
                                    timeout=self.timeout_s, check=True)
            samples, rate = parse_wav_bytes(result.stdout)
            return resample(samples, rate, self.sample_rate), self.sample_rate
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            raise TTSUnavailable(f"command TTS failed: {exc}") from exc


class TTSRouter:
    def __init__(self, chains: dict, sample_rate: int = 16000, cache_size: int = 64):
        if not isinstance(chains, dict):
            raise ValueError("TTS engine chains must be a language-to-list JSON object")
        self.sample_rate = int(sample_rate)
        self.cache_size = max(0, int(cache_size))
        self._chains = {}
        for lang, specs in chains.items():
            if not isinstance(specs, (list, tuple)):
                raise ValueError(f"TTS engine chain for {lang} must be a list")
            self._chains[str(lang)] = [self._engine(spec) for spec in specs]
        self._cache: OrderedDict[tuple[str, str], np.ndarray] = OrderedDict()
        self._lock = threading.Lock()
        self._fragment_cache: OrderedDict[tuple[str, str], np.ndarray] = OrderedDict()

    def _engine(self, spec):
        if spec is None:
            return None
        if hasattr(spec, "synthesize"):
            return spec
        if isinstance(spec, str):
            if spec == "espeak":
                return EspeakTTS()
            if spec in {"none", "beep"}:
                return None
            raise ValueError(f"unknown TTS engine: {spec}")
        if not isinstance(spec, dict):
            raise ValueError("TTS engine entries must be names or objects")
        kind = spec.get("type")
        if kind == "command":
            return CommandTTS(spec.get("command_template", spec.get("command", [])),
                              int(spec.get("sample_rate", self.sample_rate)),
                              float(spec.get("timeout_s", 30)))
        if kind == "espeak":
            return EspeakTTS()
        if kind == "none":
            return None
        raise ValueError(f"unknown TTS engine type: {kind}")

    def synthesize(self, lang: str, text: str, voice: str | None = None,
                   speed: int = 160) -> tuple[np.ndarray, int]:
        key = (lang, text)
        with self._lock:
            samples = self._cache.get(key)
            if samples is not None:
                self._cache.move_to_end(key)
                return samples, self.sample_rate
        engines = self._chains.get(lang, self._chains.get("*", []))
        failures = []
        for engine in engines:
            if engine is None:
                continue
            try:
                raw, rate = engine.synthesize(text, voice or lang, speed)
                samples = resample(raw, rate, self.sample_rate)
                self._remember(key, samples)
                return samples, self.sample_rate
            except Exception as exc:
                failures.append(f"{getattr(engine, 'name', type(engine).__name__)}: {exc}")
                log.warning("TTS engine failed for %s; trying next engine: %s", lang, exc)
        raise TTSUnavailable("; ".join(failures) or f"no TTS engine configured for {lang}")

    def cache_fragment(self, lang: str, text: str, samples: np.ndarray) -> None:
        key = (lang, text)
        with self._lock:
            self._fragment_cache[key] = samples
            self._fragment_cache.move_to_end(key)
            while len(self._fragment_cache) > self.cache_size:
                self._fragment_cache.popitem(last=False)

    def _remember(self, key: tuple[str, str], samples: np.ndarray) -> None:
        if self.cache_size == 0:
            return
        with self._lock:
            self._cache[key] = samples
            self._cache.move_to_end(key)
            while len(self._cache) > self.cache_size:
                self._cache.popitem(last=False)
