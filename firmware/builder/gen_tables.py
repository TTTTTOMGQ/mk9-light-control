#!/usr/bin/env python3
"""gen_tables.py - derive firmware v2 lookup tables and EQU constants from the
locked lighting configuration (firmware/config/lighting_config.json).

The generated asm/tables.inc is INCLUDE'd by asm/status_ext.asm and places the
tables at fixed flash address 0x6000 (inside the allowed 0x5A00-0x63FF window;
0x6400+ persistent data is never touched).

Curve semantics: the locked light_up_curve is "inhale_peak" (HTML data-curve
index 1, 0-based).  Continuous-breathing curve mode is NOT compiled.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
from fractions import Fraction
from pathlib import Path

BUILDER_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = BUILDER_DIR.parents[1]
DEFAULT_CONFIG = PROJECT_ROOT / "firmware" / "config" / "lighting_config.json"
DEFAULT_OUT = BUILDER_DIR / "asm" / "tables.inc"
TABLE_ORIGIN = 0x6040  # v3: code grows to ~0x601D, tables start at 0x6040 (still <=0x63FF)
TABLE_LIMIT = 0x6400  # exclusive; 0x6400+ is persistent data and must not be touched


class ConfigError(ValueError):
    pass


def rnd(x: float) -> int:
    return int(math.floor(x + 0.5))


def clamp8(v: int) -> int:
    return 0 if v < 0 else 255 if v > 255 else v


def smooth_ease(p: float) -> float:
    if p <= 0.0:
        return 0.0
    if p >= 1.0:
        return 1.0
    return p * p * (3.0 - 2.0 * p)


def cosine_ease(u: float) -> float:
    if u <= 0.0:
        return 0.0
    if u >= 1.0:
        return 1.0
    return 0.5 * (1.0 - math.cos(math.pi * u))


def wave256(i: int) -> float:
    return 0.5 - 0.5 * math.cos(2.0 * math.pi * i / 256.0)


def wave_steps(period_ms: int):
    """Return (integer_part, add, mod) so that 65536/period_ms = int + add/mod."""
    f = Fraction(65536, period_ms)
    i = f.numerator // f.denominator
    r = f - i
    if r == 0:
        return i, 0, 1
    return i, r.numerator, r.denominator


def _need_int(cfg: dict, key: str, lo: int, hi: int) -> int:
    v = cfg.get(key)
    if v is None:
        raise ConfigError(f"missing config field: {key}")
    if not isinstance(v, (int, float)) or isinstance(v, bool):
        raise ConfigError(f"config field {key} must be numeric")
    iv = int(round(v))
    if abs(float(v) - iv) > 1e-9:
        raise ConfigError(f"config field {key} must be an integer, got {v}")
    if not lo <= iv <= hi:
        raise ConfigError(f"config field {key}={iv} out of supported range [{lo},{hi}]")
    return iv


def generate(config_path: Path | str, out_path: Path | str | None = DEFAULT_OUT) -> dict:
    config_path = Path(config_path)
    raw = config_path.read_bytes()
    cfg = json.loads(raw.decode("utf-8"))
    config_sha = hashlib.sha256(raw).hexdigest()

    if cfg.get("light_up_curve") != "inhale_peak":
        raise ConfigError("light_up_curve must be 'inhale_peak' (HTML data-curve index 1, 0-based)")
    if int(cfg.get("curve_index_0based", -1)) != 1:
        raise ConfigError("curve_index_0based must be 1 (inhale_peak)")
    if cfg.get("running", {}).get("fill_curve", "inhale_peak") != "inhale_peak":
        raise ConfigError("running.fill_curve must be inhale_peak")

    speed = cfg.get("speed", 0)
    sp = Fraction(str(speed)).limit_denominator(1000)
    if sp <= 0 or sp > 10:
        raise ConfigError(f"unsupported speed: {speed}")
    if sp.numerator > 255 or sp.denominator > 255:
        raise ConfigError(f"speed fraction {sp} does not fit 8-bit firmware constants")

    endpoint_count = _need_int(cfg, "endpointCount", 0, 3)
    base_peak = float(cfg.get("basePeak", 0))
    plan_peak = float(cfg.get("planPeak", 0))
    valley = float(cfg.get("valley", 0))
    if not 0 <= valley < 100:
        raise ConfigError("valley must be in [0,100)")
    if not 0 < plan_peak <= 100:
        raise ConfigError("planPeak must be in (0,100]")
    if base_peak != 100:
        raise ConfigError("firmware v2 tables assume basePeak=100 (global brightness still applies in 0x4412)")

    run = cfg.get("running", {})
    weights = run.get("weights")
    if not isinstance(weights, list) or len(weights) != 4:
        raise ConfigError("running.weights must be a list of 4 numbers")
    weights = [float(w) for w in weights]
    weights_8bit = [clamp8(rnd(255.0 * w)) for w in weights]
    if "weights_8bit" in run and [int(x) for x in run["weights_8bit"]] != weights_8bit:
        raise ConfigError(f"running.weights_8bit {run['weights_8bit']} does not match rounded weights {weights_8bit}")

    f5_weights = cfg.get("f5_f8_weights")
    if not isinstance(f5_weights, list) or len(f5_weights) != 4:
        raise ConfigError("f5_f8_weights must be a list of 4 numbers")
    f5_weights = [float(w) for w in f5_weights]
    f5_weights_8bit = [clamp8(rnd(255.0 * w)) for w in f5_weights]
    if "f5_f8_weights_8bit" in cfg and [int(x) for x in cfg["f5_f8_weights_8bit"]] != f5_weights_8bit:
        raise ConfigError(f"f5_f8_weights_8bit {cfg['f5_f8_weights_8bit']} does not match rounded weights {f5_weights_8bit}")

    inhale = cfg.get("inhale_peak", {})
    amp = float(inhale.get("peak_amp", 1.2))
    peak_at = int(round(float(inhale.get("peak_at_ms", 0))))
    total_ms = int(round(float(inhale.get("total_ms", 0))))
    if amp <= 0 or peak_at <= 0 or total_ms <= peak_at:
        raise ConfigError("invalid inhale_peak parameters")
    peak_weights = [clamp8(rnd(255.0 * w * amp)) for w in weights]

    fill_step = _need_int(run, "fill_step_ms", 1, 250)
    fill_total = _need_int(run, "fill_total_ms", 1, 2000)
    if fill_total != fill_step * 4:
        raise ConfigError(f"fill_total_ms ({fill_total}) must equal 4 * fill_step_ms ({fill_step * 4})")
    leg_ms = _need_int({"legDur": run.get("leg_dur_ms", 0)}, "legDur", 1, 5000)
    leg_period16 = leg_ms * 16
    if leg_period16 % 256 != 0:
        raise ConfigError(f"leg_dur_ms*16 must be a multiple of 256 for the leg ease table (got {leg_period16})")
    leg_steps = leg_period16 // 256
    if not 1 <= leg_steps <= 255:
        raise ConfigError("leg_steps out of 8-bit range")
    if leg_ms != int(round(float(cfg.get("legDur", 0)) * 1000)):
        raise ConfigError("running.leg_dur_ms must equal legDur * 1000")
    overhang = 4 - endpoint_count
    right_max = 8 + overhang
    leg_span = 8 + 2 * overhang

    breath_ms = int(round(float(cfg.get("breathPeriod", 0)) * 1000))
    answer_freq = float(cfg.get("answerFreq", 0))
    if breath_ms <= 0 or answer_freq <= 0:
        raise ConfigError("invalid breathPeriod/answerFreq")
    answer_ms = int(round(breath_ms / answer_freq))
    if not 1 <= answer_ms <= 65535:
        raise ConfigError("answer period out of range")
    br = cfg.get("breathing", {})
    if br:
        if int(round(float(br.get("approval_period_ms", breath_ms)))) != breath_ms:
            raise ConfigError("breathing.approval_period_ms must equal breathPeriod*1000")
        if int(round(float(br.get("plan_period_ms", breath_ms)))) != breath_ms:
            raise ConfigError("breathing.plan_period_ms must equal breathPeriod*1000")
        if int(round(float(br.get("answer_period_ms", answer_ms)))) != answer_ms:
            raise ConfigError("breathing.answer_period_ms must equal breathPeriod/answerFreq*1000")
        if int(br.get("answer_freq", 0) * 1000) != int(round(answer_freq * 1000)):
            raise ConfigError("breathing.answer_freq must equal answerFreq")
        if int(br.get("valley_pct", 0)) != int(round(valley)):
            raise ConfigError("breathing.valley_pct must equal valley")
        if int(br.get("plan_peak_pct", 0)) != int(round(plan_peak)):
            raise ConfigError("breathing.plan_peak_pct must equal planPeak")

    err = cfg.get("error", {})
    error_ms = _need_int({"errorPhase": cfg.get("errorPhase", error_ms_fallback) if False else err.get("phase_ms", cfg.get("errorPhase"))}, "errorPhase", 1, 255) if False else int(round(float(err.get("phase_ms", cfg.get("errorPhase", 0)))))
    if not 1 <= error_ms <= 255:
        raise ConfigError("errorPhase must fit in 8 bits (1..255 ms)")
    if int(round(float(cfg.get("errorPhase", 0)))) != error_ms:
        raise ConfigError("error.phase_ms must equal errorPhase")

    trans = cfg.get("transition", {})
    trans_full = int(round(float(trans.get("full_bright_ms", 0))))
    trans_fade = int(round(float(trans.get("fade_to_dark_ms", 0))))
    trans_total = int(round(float(trans.get("total_ms", 0))))
    unread = cfg.get("unread", {})
    unread_rise = int(round(float(unread.get("fade_in_ms", 0))))
    if trans_full <= 0 or trans_fade <= 0:
        raise ConfigError("transition full_bright_ms / fade_to_dark_ms must be positive")
    if trans_total != trans_full + trans_fade:
        raise ConfigError(f"transition.total_ms ({trans_total}) must equal full_bright_ms+fade_to_dark_ms ({trans_full + trans_fade})")
    if trans_full != trans_fade or unread_rise != trans_full:
        raise ConfigError("firmware v3 shares one 8ms-step EASE table for full-bright, fade-to-dark and unread fade-in; "
                          f"full_bright_ms={trans_full}, fade_to_dark_ms={trans_fade}, unread.fade_in_ms={unread_rise} must all be equal")
    if trans_full % 8 != 0 or not 8 <= trans_full <= 4000:
        raise ConfigError("transition duration must be a multiple of 8 ms and <= 4000 ms for the shared 8ms-step EASE table")
    if trans_total > 65535:
        raise ConfigError("transition total_ms out of 16-bit range")

    breath_steps = wave_steps(breath_ms)
    answer_steps = wave_steps(answer_ms)
    for name, steps in (("breath", breath_steps), ("answer", answer_steps)):
        i, a, m = steps
        if not (0 <= i <= 255 and 0 <= a <= 255 and 1 <= m <= 255 and a < m):
            raise ConfigError(f"wave step constants for {name} do not fit 8-bit arithmetic: {steps}")

    plan_scale = rnd(plan_peak / 100.0 * 256.0)
    valley_off = rnd(valley / 100.0 * 255.0)
    valley_slope = rnd((1.0 - valley / 100.0) * 256.0)
    if plan_scale > 255:
        raise ConfigError("plan peak scale does not fit 8-bit")

    # ---- lookup tables (all values 0..255) ----
    inhale_tbl = []
    for age in range(total_ms + 1):
        if age <= 0:
            val = 0.0
        elif age >= total_ms:
            factor = 1.0
            val = 255.0 * factor / amp
        elif age < peak_at:
            factor = amp * smooth_ease(age / peak_at)
            val = 255.0 * factor / amp
        else:
            q = (age - peak_at) / (total_ms - peak_at)
            factor = 1.0 + (amp - 1.0) * (1.0 - smooth_ease(q))
            val = 255.0 * factor / amp
        inhale_tbl.append(clamp8(rnd(val)))
    wave_tbl = [clamp8(rnd(255.0 * wave256(i))) for i in range(256)]
    # leg_steps + 1 entries for linear interpolation between j and j+1
    leg_ease_tbl = [clamp8(rnd(255.0 * cosine_ease(j / leg_steps))) for j in range(leg_steps + 1)]
    # EASE table: 8 ms per entry (matches the ~8ms main-loop tick), value
    # round(255*smoothEase(elapsed/trans_full)). Index = elapsed_ms >> 3;
    # full-bright / fade-to-dark / unread fade-in all use it.
    ease_tbl = [clamp8(rnd(255.0 * smooth_ease((j * 8) / float(trans_full)))) for j in range(trans_full // 8)]

    tables = [
        ("W8_TBL", weights_8bit),
        ("WPEAK_TBL", peak_weights),
        ("W5_TBL", f5_weights_8bit),
        ("INHALE_TBL", inhale_tbl),
        ("WAVE_TBL", wave_tbl),
        ("LEGEASE_TBL", leg_ease_tbl),
        ("EASE_TBL", ease_tbl),
    ]
    addr = TABLE_ORIGIN
    table_info = {}
    for name, vals in tables:
        table_info[name] = {"addr": addr, "size": len(vals)}
        addr += len(vals)
    if addr > TABLE_LIMIT:
        raise ConfigError(f"tables end at 0x{addr:04X}, beyond allowed 0x{TABLE_LIMIT:04X}")

    consts = {
        "CFG_SPEED_NUM": sp.numerator,
        "CFG_SPEED_DEN": sp.denominator,
        "CFG_FILL_STEP": fill_step,
        "CFG_FILL_TOTAL": fill_total,
        "CFG_LEG_PERIOD16": leg_period16,
        "CFG_LEG_STEPS": leg_steps,
        "CFG_INHALE_PEAK": peak_at,
        "CFG_INHALE_TOTAL": total_ms,
        "CFG_ERR_PHASE": error_ms,
        "CFG_TRANS_FULL": trans_full,
        "CFG_TRANS_FADE": trans_fade,
        "CFG_TRANS_END": trans_total,
        "CFG_UNREAD_RISE": unread_rise,
        "CFG_PLAN_SCALE": plan_scale,
        "CFG_VALLEY_OFF": valley_off,
        "CFG_VALLEY_SLOPE": valley_slope,
        "CFG_RUN_RIGHTMAX": right_max,
        "CFG_RUN_LEGSPAN": leg_span,
        "CFG_RUN_OVERHANG": overhang,
        "CFG_GEN_BREATH_INT": breath_steps[0],
        "CFG_GEN_BREATH_ADD": breath_steps[1],
        "CFG_GEN_BREATH_MOD": breath_steps[2],
        "CFG_GEN_ANSWER_INT": answer_steps[0],
        "CFG_GEN_ANSWER_ADD": answer_steps[1],
        "CFG_GEN_ANSWER_MOD": answer_steps[2],
    }
    for k, v in consts.items():
        if not 0 <= v <= 65535:
            raise ConfigError(f"constant {k}={v} out of range")

    lines = [
        "; ============================================================================",
        "; AUTO-GENERATED by firmware/builder/gen_tables.py - do not edit by hand.",
        f"; source config: firmware/config/lighting_config.json  sha256={config_sha}",
        f"; table origin 0x{TABLE_ORIGIN:04X}, end 0x{addr:04X} (exclusive); 0x6400+ untouched",
        "; curve: light_up_curve=inhale_peak (HTML data-curve index 1, 0-based)",
        "; ============================================================================",
        "",
        "; ---- derived constants (used by asm/status_ext.asm) ----",
    ]
    for k, v in consts.items():
        lines.append(f"{k} EQU {v}")
    lines += ["", f"        ORG 0x{TABLE_ORIGIN:04X}", ""]
    for name, vals in tables:
        lines.append(f"; {name}: 0x{table_info[name]['addr']:04X}..0x{table_info[name]['addr'] + len(vals) - 1:04X} ({len(vals)} bytes)")
        lines.append(f"{name}:")
        for i in range(0, len(vals), 16):
            chunk = vals[i:i + 16]
            lines.append("        DB " + ", ".join(str(v) for v in chunk))
        lines.append("")
    lines.append("TABLES_END:")
    lines.append("")

    out_path = Path(out_path) if out_path else None
    if out_path:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text("\n".join(lines), encoding="utf-8", newline="\n")

    return {
        "config_path": str(config_path),
        "config_sha256": config_sha,
        "origin": TABLE_ORIGIN,
        "end": addr,
        "size": addr - TABLE_ORIGIN,
        "tables": {k: {"addr": v["addr"], "end": v["addr"] + v["size"] - 1, "size": v["size"]} for k, v in table_info.items()},
        "constants": consts,
        "weights_8bit": weights_8bit,
        "peak_weights_8bit": peak_weights,
        "f5_f8_weights_8bit": f5_weights_8bit,
        "tables_sha256": hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest(),
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Generate firmware v2 tables from lighting_config.json")
    ap.add_argument("--config", default=str(DEFAULT_CONFIG))
    ap.add_argument("--out", default=str(DEFAULT_OUT))
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args(argv)
    try:
        info = generate(args.config, args.out)
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 1
    if not args.quiet:
        print(f"config sha256: {info['config_sha256']}")
        print(f"tables: 0x{info['origin']:04X}..0x{info['end'] - 1:04X} ({info['size']} bytes)")
        for name, t in info["tables"].items():
            print(f"  {name:12s} 0x{t['addr']:04X}..0x{t['end']:04X} ({t['size']}B)")
        print(f"weights W8={info['weights_8bit']} WPEAK={info['peak_weights_8bit']} W5={info['f5_f8_weights_8bit']}")
        print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
