"""PPDA label -> 6 short English sentences (Haiku 4.5). No IMU / sensor input.

One LLM call per unique activity_name. Same SensorSim provider path as
build_exp2_textaug.py (config.yaml narrator = anthropic/claude-haiku-4-5-20251001).

Usage:
  python build_ppda_label_texts.py --ping
  python build_ppda_label_texts.py --smoke
  python build_ppda_label_texts.py          # remaining uncached labels
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
from pathlib import Path

SENSORSIM = "/projects/besp/miralemzhang/SensorSim"
if SENSORSIM not in sys.path:
    sys.path.insert(0, SENSORSIM)

PPDA_MANIFEST = Path("/projects/besp/miralemzhang/UniMTS_22lk/ppdaplus_22lk_v2/manifest.json")
CACHE_PATH = Path("/work/nvme/besp/miralemzhang/joint_pool_22lk/ppda_label_texts_cache.json")
N_SENT = 6
MIN_WORDS = 3
MAX_WORDS = 15
MAX_RETRY = 3
BANNED = re.compile(
    r"\b(sensor|sensors|imu|imus|wearable|wearables|hz|sampling|accelerometer|gyroscope|device placement)\b",
    re.I,
)

SMOKE_LABELS = ("Walking", "Knees Bending (crouching)", "climbingup")


def prompt_for(label: str) -> str:
    return (
        f'The activity label is: "{label}"\n'
        "\n"
        "Write exactly 6 different short English sentences describing a person "
        "doing this activity.\n"
        "\n"
        "Rules:\n"
        "- Use only the activity label. Do not mention sensors, IMUs, wearables, "
        "sampling rate, Hz, or device placement.\n"
        "- Output exactly 6 lines. No numbering, bullets, or leading dashes.\n"
        "- Each line is one simple sentence, about 10 words, in the style of: "
        '"A person is walking."\n'
        "- Do not write anything before or after the 6 lines.\n"
    )


def _word_count(s: str) -> int:
    return len(re.findall(r"[A-Za-z0-9']+", s))


def parse_six(content: str) -> list[str]:
    out = []
    for raw in (content or "").splitlines():
        l = raw.strip().lstrip("-*").strip()
        l = re.sub(r"^\d+[\.)]\s*", "", l).strip()
        if l:
            out.append(l)
    return out[:N_SENT]


def validate(lines: list[str]) -> list[str]:
    errs = []
    if len(lines) != N_SENT:
        errs.append(f"got {len(lines)} lines, want {N_SENT}")
    for i, s in enumerate(lines):
        n = _word_count(s)
        if n < MIN_WORDS or n > MAX_WORDS:
            errs.append(f"line{i+1} words={n} (want {MIN_WORDS}-{MAX_WORDS}): {s!r}")
        if BANNED.search(s):
            errs.append(f"line{i+1} banned sensor wording: {s!r}")
    return errs


def _load_provider():
    repo = Path(SENSORSIM)
    env = repo / ".env"
    try:
        from dotenv import load_dotenv
        load_dotenv(str(env))
    except Exception:
        if env.exists():
            for line in env.read_text().splitlines():
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))
    key = os.environ.get("ANTHROPIC_API_KEY", "")
    if not key:
        raise SystemExit("ANTHROPIC_API_KEY missing after loading SensorSim/.env")
    from agents.simulator.config import load_deps
    deps, _cfg = load_deps(config_path=repo / "config.yaml")
    return deps.provider, deps.model_for("narrator")


def unique_labels(manifest: Path) -> list[str]:
    man = json.loads(manifest.read_text())
    return sorted({s["activity_name"] for s in man["streams"] if not s.get("is_background")})


def load_cache(path: Path) -> dict:
    if path.exists():
        return json.loads(path.read_text())
    return {}


def save_cache(path: Path, cache: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(cache, ensure_ascii=True, indent=1) + "\n", encoding="utf-8")
    tmp.replace(path)


def report(label: str, prompt: str, raw: str, lines: list[str], errs: list[str]) -> None:
    print("=" * 72, flush=True)
    print(f"LABEL: {label!r}", flush=True)
    print("- prompt -", flush=True)
    print(prompt, end="" if prompt.endswith("\n") else "\n", flush=True)
    print("- raw model output -", flush=True)
    print(raw, flush=True)
    print("- parsed lines (word counts) -", flush=True)
    for i, s in enumerate(lines, 1):
        print(f"  {i}. [{_word_count(s):2d}w] {s}", flush=True)
    if errs:
        print("- VALIDATE FAIL -", flush=True)
        for e in errs:
            print(f"  {e}", flush=True)
    else:
        print("- VALIDATE OK -", flush=True)


async def gen_one(provider, model, label: str, temperature: float):
    prompt = prompt_for(label)
    last_raw = ""
    last_lines: list[str] = []
    last_errs: list[str] = []
    for attempt in range(1, MAX_RETRY + 1):
        resp = await provider.chat_with_retry(
            messages=[{"role": "user", "content": prompt}],
            model=model, max_tokens=400, temperature=temperature)
        last_raw = resp.content or ""
        last_lines = parse_six(last_raw)
        last_errs = validate(last_lines)
        if not last_errs:
            return prompt, last_raw, last_lines, last_errs, attempt
        print(f"  retry {attempt}/{MAX_RETRY} for {label!r}: {last_errs}", flush=True)
    return prompt, last_raw, last_lines, last_errs, MAX_RETRY


async def run(labels: list[str], cache: dict, cache_path: Path,
              temperature: float, force: bool):
    todo = [l for l in labels if force or l not in cache]
    if not todo:
        print(f"[skip] all {len(labels)} labels already cached", flush=True)
        return cache
    provider, model = _load_provider()
    print(f"[llm] model={model} n={len(todo)} temp={temperature}", flush=True)
    for lab in todo:
        prompt, raw, lines, errs, attempt = await gen_one(
            provider, model, lab, temperature)
        report(lab, prompt, raw, lines, errs)
        if errs:
            raise SystemExit(f"FAILED after {attempt} attempts: {lab!r} {errs}")
        cache[lab] = lines
        save_cache(cache_path, cache)
        print(f"[ok] cached {lab!r} ({attempt} attempt(s)) -> {cache_path}", flush=True)
    return cache


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--manifest", default=str(PPDA_MANIFEST))
    ap.add_argument("--cache", default=str(CACHE_PATH))
    ap.add_argument("--temperature", type=float, default=0.8)
    ap.add_argument("--ping", action="store_true", help="Walking only")
    ap.add_argument("--smoke", action="store_true",
                    help="3 labels: Walking, Knees Bending (crouching), climbingup")
    ap.add_argument("--force", action="store_true", help="re-call even if cached")
    args = ap.parse_args()
    cache_path = Path(args.cache)

    all_labels = unique_labels(Path(args.manifest))
    print(f"[manifest] {len(all_labels)} unique activity_name", flush=True)
    if args.ping:
        want = ["Walking"]
    elif args.smoke:
        want = list(SMOKE_LABELS)
    else:
        want = all_labels
    missing = [l for l in want if l not in all_labels]
    if missing:
        raise SystemExit(f"labels not in manifest: {missing}")

    cache = load_cache(cache_path)
    asyncio.run(run(want, cache, cache_path, args.temperature, args.force))


if __name__ == "__main__":
    main()
