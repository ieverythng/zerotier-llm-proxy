"""One fixed, opt-in PolyStrata recipe. No executable selection over HTTP."""

from __future__ import annotations

import hashlib
import os
import sys
from pathlib import Path
from .registry import StackError

ROOT = Path(__file__).resolve().parents[1]
MODEL = "inkling2-unbound-fast"
KIND = "polystrata-loopback"
CTX = 150016
COLD_RAM_MIB, COLD_VRAM_MIB = 3709, 14823
ENGINE = ROOT / ".runtime/hill-r43/engines/PolyStrata-v0.2.20-poly.16-cuda"
CUDA = ROOT / ".runtime/local-model-deps/llama-b13494-win-cuda135"
STORE = Path("D:/MODELS/watson-r43")
WEIGHT = STORE / "pi/Inkling-2-Mini-Unbound-v3-Fast-pi-final-Q3mix.gguf"
VISION = STORE / "vision/mmproj-F16.gguf"
PINS = {
    ENGINE
    / "strata-poly.exe": "ad809f2d0d96388dd77fdbe2806e0a2738f46d90d5c9a6125ebc291b6c771244",
    ENGINE
    / "strata-vision.exe": "131200f59664606c8bcc981614b5660408248f95c5a36756440a36f0479a49c9",
    CUDA
    / "cublas64_13.dll": "db5a1d5a0ed0ef126e005fc7449d3584353aaeb8739a18d716fe74be1254a3da",
    CUDA
    / "cublasLt64_13.dll": "ca478e1ea932f883ef4fc284f8f33d910079df4e77f9a2ec38d9b4387795f96f",
    WEIGHT: "4cc0134e6840b9ef43005bb3657eb4ed134ab81478853d173de206458bd03c5e",
    VISION: "3bff75ffeb2d6e0371ba7bd42e30d26a7d98aea681fa44b03b5a20891cfa2c5f",
    STORE
    / "sq/tokenizer.json": "7f332727f9a3f093dd452a39cc978e6757627e5dad1b0673aa4e75174f236dd6",
    STORE
    / "sq/chat_template.jinja": "53a9035f3255945704b5857657cfb00c1165090c0641c4f782a0cbf268cc16dc",
}


def profile():
    return dict(
        id=MODEL,
        name="Inkling Unbound Fast · PolyStrata",
        backend_kind=KIND,
        path=str(WEIGHT),
        engine=str(ENGINE / "strata-poly.exe"),
        mmproj=str(VISION),
        mmproj_gpu=False,
        context=CTX,
        minimum_context=CTX,
        maximum_context=CTX,
        context_presets=[CTX],
        max_output_tokens=10000,
        default_output_tokens=4096,
        input=["text", "image"],
        reasoning_effort="low",
        kv_cache="q4_0",
        estimated_vram_mib=14311,
        experimental_resources=dict(
            minimum_available_ram_gib=1.5, minimum_free_vram_mib=512
        ),
        startup_timeout_seconds=310,
        validation="Managed · 139023 mixed tokens verified · one inline image · CPU projector",
        tested_prompt_tokens=139023,
    )


def fingerprint():
    if any(
        f not in PINS for f in ENGINE.iterdir() if f.suffix.lower() in {".dll", ".exe"}
    ):
        raise StackError("Unexpected PolyStrata executable or DLL.", 503)
    result = []
    for path in PINS:
        if not path.is_file() or path.resolve() != path:
            raise StackError("PolyStrata files missing or redirected.", 503)
        st = path.stat()
        result.append(
            (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
        )
    return result


def verify():
    initial = fingerprint()
    for path, pin in PINS.items():
        with path.open("rb") as f:
            if hashlib.file_digest(f, "sha256").hexdigest() != pin:
                raise StackError("PolyStrata artifact hash mismatch.", 503)

    def unchanged():
        if fingerprint() != initial:
            raise StackError("PolyStrata artifacts changed.", 503)

    unchanged()
    return unchanged


def register(registry, state, generation):
    # This activation marker is private to the supervisor. Never accept a command,
    # model path, or interpreter override from it or from an API registration.
    flag = ROOT / ".runtime/local-stack/enable-unbound-fast"
    if not generation or os.name != "nt" or state.resolve() != flag.parent:
        return
    try:
        if (not flag.is_file() or flag.is_symlink() or flag.resolve() != flag
                or flag.read_bytes() != b"poly.16/pi-v3/150016\n"):
            return
        fingerprint()
    except (OSError, StackError):
        # A detached model drive must not disable the independent Classic route.
        # Never advertise a substitute for this id.
        return
    if any(m["id"] == MODEL for m in registry["models"]):
        raise StackError("Duplicate PolyStrata id.", 503)
    registry["models"].append(profile())


def launch_args(model, context, port, generation):
    if (
        not generation
        or model != profile()
        or context != CTX
        or port != 18081
        or os.name != "nt"
    ):
        raise StackError("Not the supervised PolyStrata recipe.", 503)
    # Avoid a venv redirector: the backend listener must belong to this exact PID.
    env = {
        k: v
        for k, v in os.environ.items()
        if k.upper()
        in {
            "SYSTEMROOT",
            "WINDIR",
            "TEMP",
            "TMP",
            "SYSTEMDRIVE",
            "COMSPEC",
            "NUMBER_OF_PROCESSORS",
            "LOCAL_STACK_GENERATION",
            "LLAMA_CPP_API_KEY",
        }
    }
    env["PATH"] = str(Path(env["SYSTEMROOT"]) / "System32")
    return [
        sys._base_executable,
        "-I",
        "-B",
        str(ROOT / "local_stack/poly_serve.py"),
    ], env
