"""Persistent Ambiguous Description notes, resolution guidance, and override application.

Stores user/vendor resolution notes and selected likely-resolution choices in an
atomic, human-editable JSON database (``data/ambiguous_resolutions.json``) keyed by
``"{source_id}|{normalized_url}"``.

Two workflows are supported side-by-side:
1. **Free-text / vendor reply Notes**: parsed automatically by ``parse_resolution_note()``
   to extract confirmed kit layouts (e.g. ``1x24GB``, ``2x32GB``), MPNs, speeds (MT/s),
   full 4-number timings, CAS latencies, or intent directives (``trust mpn``, ``trust title``,
   ``exclude``). Notes can also be inspected or edited directly in JSON or the UI.
2. **Ranked Likely Resolutions**: ``build_ambiguous_guidance()`` generates tailored, one-click
   resolution candidates plus a concise ``needed_info`` checklist for each issue type.
"""

from __future__ import annotations

import json
import re
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from .models import (
    _COLOR_FAMILY_MAP,
    _KIT_EXPECTED_GB,
    SUPPORTED_KITS,
    SUPPORTED_SPEEDS,
    AmbiguousListing,
    RamListing,
    _extract_mpn_color,
    _extract_speed_from_mpn,
    _extract_title_color,
    clean_text,
    compute_latency_ns,
    decode_corsair_mpn,
    decode_kingston_mpn,
    decode_klevv_mpn,
    decode_patriot_mpn,
    decode_teamgroup_mpn,
    detect_kit_config,
    extract_brand,
    extract_full_timings_from_text,
    extract_module_color,
    extract_mpn,
    extract_mpn_cas,
    extract_profile,
    extract_speed_mt,
    extract_timings,
)

RESOLUTIONS_DB_PATH = Path(__file__).resolve().parent.parent / "data" / "ambiguous_resolutions.json"
_DB_LOCK = threading.Lock()

_KIT_CAP_GB = dict(_KIT_EXPECTED_GB)


def make_resolution_key(source_id: Optional[str], url: Optional[str]) -> str:
    """Return canonical storage key ``'{source_id}|{base_url}'`` for an ambiguous listing."""
    sid = (source_id or "").strip().lower()
    base_url = (url or "").split("#")[0].strip()
    return f"{sid}|{base_url}"


def load_resolutions_db(db_path: Path = RESOLUTIONS_DB_PATH) -> Dict[str, Any]:
    """Load persisted ambiguous-description notes and resolution decisions from disk."""
    with _DB_LOCK:
        if not db_path.exists():
            return {"version": 1, "entries": {}}
        try:
            data = json.loads(db_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("entries"), dict):
                return {"version": int(data.get("version", 1)), "entries": data["entries"]}
        except Exception:
            pass
        return {"version": 1, "entries": {}}


def save_resolutions_db(db: Dict[str, Any], db_path: Path = RESOLUTIONS_DB_PATH) -> None:
    """Atomically write ``data/ambiguous_resolutions.json`` via a temporary sibling file."""
    with _DB_LOCK:
        try:
            db_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = db_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(db, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(db_path)
        except Exception:
            pass


def _get_attr(obj: Any, name: str, default: Any = None) -> Any:
    """Read an attribute uniformly from a dict or dataclass instance."""
    return obj.get(name, default) if isinstance(obj, dict) else getattr(obj, name, default)


def _set_attr(obj: Any, name: str, value: Any) -> None:
    """Assign an attribute uniformly on a dict or dataclass instance."""
    if isinstance(obj, dict):
        obj[name] = value
    else:
        setattr(obj, name, value)


def _decode_mpn_authoritative_specs(mpn: Optional[str]) -> Dict[str, Any]:
    """Collect any authoritative MPN specs (capacity, speed, CL, brand, RGB, series)."""
    if not mpn:
        return {}
    u = mpn.strip().upper()
    out: Dict[str, Any] = {"mpn": u}
    spd = _extract_speed_from_mpn(u)
    cas = extract_mpn_cas(u)
    if spd:
        out["speed_mt"] = spd
    if cas:
        out["cas_latency"] = cas
    kg = decode_kingston_mpn(u)
    tg = decode_teamgroup_mpn(u) if not kg else None
    cm = decode_corsair_mpn(u) if not (kg or tg) else None
    pt = decode_patriot_mpn(u) if not (kg or tg or cm) else None
    kv = decode_klevv_mpn(u) if not (kg or tg or cm or pt) else None
    for dec, bname in ((kg, "Kingston"), (tg, "TeamGroup"), (cm, "Corsair"), (pt, "Patriot"), (kv, "Klevv")):
        if dec:
            out["brand"] = bname
            if dec.get("capacity_gb"):
                out["capacity_gb"] = dec["capacity_gb"]
            if dec.get("kit_modules") and dec.get("capacity_gb"):
                mods = int(dec["kit_modules"])
                cap = int(dec["capacity_gb"])
                if mods in (1, 2) and cap % mods == 0:
                    cfg = f"{mods}x{cap // mods}GB"
                    if cfg in SUPPORTED_KITS:
                        out["kit_config"] = cfg
            if dec.get("is_rgb") is not None:
                out["rgb"] = bool(dec["is_rgb"])
            if dec.get("series_name"):
                out["dimm_series"] = dec["series_name"]
            break
    return out


def _extract_db_timings_from_summary(summary: str) -> Optional[str]:
    """Extract OEM timing tuple quoted after ``specifies`` in a timings-conflict summary."""
    m = re.search(r"specifies\s+([2-6]\d-\d{2}-\d{2}-\d{2,3})\b", summary or "", flags=re.I)
    return m.group(1) if m else None


def analyze_ambiguous_color_match(
    amb_item: Any,
    main_item: Optional[Any] = None,
) -> Dict[str, Any]:
    """Compare MPN-encoded colour against listing title/description colour.

    Returns a structured dict with ``status`` (``match`` | ``mismatch`` | ``unclear``),
    ``mpn_color``, ``mpn_color_source``, ``desc_color``, and human-readable ``summary``.
    """
    title = str(_get_attr(amb_item, "title", "") or "")
    details = str(_get_attr(amb_item, "issue_details", "") or "")
    mpn = _get_attr(amb_item, "mpn") or (_get_attr(main_item, "mpn") if main_item else None)
    if not mpn:
        mpn = extract_mpn(title) or extract_mpn(details)

    mpn_col, mpn_src = _extract_mpn_color(mpn)
    title_col = _extract_title_color(title)
    details_col = _extract_title_color(details)

    if title_col and details_col:
        tf = _COLOR_FAMILY_MAP.get(title_col.lower(), title_col.lower())
        df = _COLOR_FAMILY_MAP.get(details_col.lower(), details_col.lower())
        if tf != df:
            return {
                "status": "unclear",
                "mpn_color": mpn_col,
                "mpn_color_source": mpn_src,
                "desc_color": f"{title_col} / {details_col}",
                "summary": f"Unclear colour match: title states '{title_col}' while description states '{details_col}'.",
            }

    desc_col = title_col or details_col
    if mpn_col and desc_col:
        m_fam = _COLOR_FAMILY_MAP.get(mpn_col.lower(), mpn_col.lower())
        d_fam = _COLOR_FAMILY_MAP.get(desc_col.lower(), desc_col.lower())
        if m_fam != d_fam:
            return {
                "status": "mismatch",
                "mpn_color": mpn_col,
                "mpn_color_source": mpn_src,
                "desc_color": desc_col,
                "summary": f"Colour mismatch: MPN '{mpn}' encodes {mpn_col} ({mpn_src}), while description states {desc_col}.",
            }
        return {
            "status": "match",
            "mpn_color": mpn_col,
            "mpn_color_source": mpn_src,
            "desc_color": desc_col,
            "summary": f"Matched: MPN ({mpn_col}) matches description ({desc_col}).",
        }

    if mpn_col and not desc_col:
        return {
            "status": "unclear",
            "mpn_color": mpn_col,
            "mpn_color_source": mpn_src,
            "desc_color": None,
            "summary": f"Unclear colour match: MPN '{mpn}' encodes {mpn_col} ({mpn_src}), but description does not state a colour.",
        }
    if desc_col and not mpn_col:
        why = f"MPN '{mpn}' does not encode heatspreader colour" if mpn else "no MPN is available"
        return {
            "status": "unclear",
            "mpn_color": None,
            "mpn_color_source": None,
            "desc_color": desc_col,
            "summary": f"Unclear colour match: description states {desc_col}, but {why}.",
        }
    subj = f"MPN '{mpn}'" if mpn else "the listing"
    return {
        "status": "unclear",
        "mpn_color": None,
        "mpn_color_source": None,
        "desc_color": None,
        "summary": f"Unclear colour match: neither {subj} nor the description specifies a colour.",
    }


def build_ambiguous_guidance(
    amb_item: Any,
    main_item: Optional[Any] = None,
) -> Dict[str, Any]:
    """Build exact ``needed_info``, tailored ``suggested_fix``, and ranked ``resolution_options``."""
    issue_type = str(_get_attr(amb_item, "issue_type", "") or "")
    title = str(_get_attr(amb_item, "title", "") or "")
    summary = str(_get_attr(amb_item, "issue_summary", "") or "")
    details = str(_get_attr(amb_item, "issue_details", "") or "")
    mpn = _get_attr(amb_item, "mpn") or (_get_attr(main_item, "mpn") if main_item else None)
    detected_kits = list(_get_attr(amb_item, "detected_kits", ()) or ())
    speed_mt = _get_attr(amb_item, "speed_mt") or (_get_attr(main_item, "speed_mt") if main_item else None)

    mpn_specs = _decode_mpn_authoritative_specs(mpn)
    cur_timings = _get_attr(main_item, "timings") if main_item else None
    cur_cas = _get_attr(main_item, "cas_latency") if main_item else None
    oem_timings = _extract_db_timings_from_summary(summary)

    needed_info: List[str] = []
    options: List[Dict[str, Any]] = []
    tailored_fix = str(_get_attr(amb_item, "suggested_fix", "") or "")

    if issue_type == "Missing Module Layout":
        cap_m = re.search(r"\b(\d+)\s*gb\b", summary, flags=re.I) or re.search(r"\b(\d+)\s*gb\b", title, flags=re.I)
        cap_gb = int(cap_m.group(1)) if cap_m else None
        title_explicit = re.search(r"\((\d)\s*[x×*]\s*(\d+)\s*gb\)", title, flags=re.I)
        needed_info.append(
            f"Confirm exact stick count & capacity per stick (e.g. {'1x24GB vs 2x12GB' if cap_gb == 24 else '1xN GB vs 2xM GB'})."
        )
        if not mpn:
            needed_info.append("Confirm manufacturer MPN from box label or retailer SKU sheet.")

        if title_explicit:
            cnt, per = int(title_explicit.group(1)), int(title_explicit.group(2))
            cfg = f"{cnt}x{per}GB"
            if cfg in SUPPORTED_KITS:
                options.append({
                    "id": f"use_kit_{cfg}",
                    "label": f"Resolve as {cfg} ({'Single Module' if cnt == 1 else 'Dual-Channel Kit'} shown in title)",
                    "description": f"Accept '{cfg}' as genuine and ignore contradictory channel/packaging phrasing.",
                    "overrides": {
                        "action": "apply",
                        "kit_config": cfg,
                        "capacity_gb": _KIT_CAP_GB[cfg],
                        "clear_warning": True,
                    },
                })
        if cap_gb in (16, 24, 32, 48, 64, 128):
            for cfg in SUPPORTED_KITS:
                if _KIT_CAP_GB[cfg] == cap_gb and not any(o["id"] == f"use_kit_{cfg}" for o in options):
                    kind = "Single Module" if cfg.startswith("1x") else "Dual-Channel Kit"
                    options.append({
                        "id": f"use_kit_{cfg}",
                        "label": f"Resolve as {cfg} ({kind})",
                        "description": f"Promote listing into the {cfg} ({cap_gb}GB) price table.",
                        "overrides": {
                            "action": "apply",
                            "kit_config": cfg,
                            "capacity_gb": cap_gb,
                            "clear_warning": True,
                        },
                    })
        tailored_fix = f"Verify stick layout ({' vs '.join(o['id'].replace('use_kit_', '') for o in options) or 'NxM GB'}) and MPN."

    elif issue_type == "Conflicting Capacity":
        needed_info.append(
            f"Confirm which module configuration is physically sold ({' vs '.join(detected_kits) if detected_kits else 'title vs description'})."
        )
        if not mpn:
            needed_info.append("Confirm manufacturer MPN to verify total kit GB.")
        for idx, cfg in enumerate(detected_kits):
            if cfg in SUPPORTED_KITS:
                cap_gb = _KIT_CAP_GB[cfg]
                where = "title" if idx == 0 else "description text"
                options.append({
                    "id": f"use_kit_{cfg}",
                    "label": f"Keep as {cfg} ({cap_gb}GB — matches {where})",
                    "description": f"Override conflicting listing text and promote into the {cfg} table.",
                    "overrides": {
                        "action": "apply",
                        "kit_config": cfg,
                        "capacity_gb": cap_gb,
                        "clear_warning": True,
                    },
                })
        if mpn_specs.get("kit_config"):
            cfg = mpn_specs["kit_config"]
            if not any(o["id"] == f"use_kit_{cfg}" for o in options):
                options.append({
                    "id": f"use_kit_{cfg}",
                    "label": f"Trust MPN layout {cfg} ({mpn_specs['capacity_gb']}GB)",
                    "description": f"Follow MPN '{mpn}' configuration.",
                    "overrides": {
                        "action": "apply",
                        "kit_config": cfg,
                        "capacity_gb": mpn_specs["capacity_gb"],
                        "trust_mpn": True,
                        "clear_warning": True,
                    },
                })

    elif issue_type == "MPN / Title Mismatch":
        has_cap = "Capacity conflict:" in summary
        has_spd = "Speed conflict:" in summary
        has_cas = "CAS conflict:" in summary
        has_tim = "Timings conflict:" in summary

        if has_cap:
            needed_info.append("Confirm true shipped capacity (GB) and kit layout (`2x16GB` vs `2x32GB`, etc.).")
            needed_info.append(f"Verify whether MPN '{mpn}' belongs on this listing or came from another variant.")
        if has_spd:
            needed_info.append(
                f"Confirm actual rated transfer speed (`{mpn_specs.get('speed_mt', '?')} MT/s` from MPN vs `{speed_mt or '?'} MT/s` in title)."
            )
        if has_cas or has_tim:
            target_tim = oem_timings or (f"CL{mpn_specs['cas_latency']}" if mpn_specs.get("cas_latency") else "OEM datasheet timings")
            needed_info.append(
                f"Confirm authoritative timings (`{target_tim}` per OEM spec vs `{cur_timings or (f'CL{cur_cas}' if cur_cas else 'listing')}`)."
            )
        if not needed_info:
            needed_info.append(f"Confirm retailer spec vs manufacturer SKU '{mpn}'.")

        # Build concise tailored suggested_fix replacing generic "speed rating" boilerplate
        fix_parts: List[str] = []
        if has_cap:
            fix_parts.append(f"verify true capacity vs MPN '{mpn}'")
        if has_spd:
            fix_parts.append(f"align rated speed ({mpn_specs.get('speed_mt', '?')} MT/s vs {speed_mt or '?'} MT/s)")
        if has_cas or has_tim:
            fix_parts.append(f"align timings/CL ({oem_timings or cur_timings or '?'})")
        if fix_parts:
            tailored_fix = f"Verify SKU '{mpn}': " + "; ".join(fix_parts) + "."

        # Option 1: Trust Manufacturer MPN / OEM DB
        mpn_ov: Dict[str, Any] = {"action": "apply", "trust_mpn": True, "clear_warning": True}
        mpn_desc_bits: List[str] = []
        if has_cap and mpn_specs.get("capacity_gb"):
            mpn_ov["capacity_gb"] = mpn_specs["capacity_gb"]
            if mpn_specs.get("kit_config"):
                mpn_ov["kit_config"] = mpn_specs["kit_config"]
            mpn_desc_bits.append(f"{mpn_specs.get('kit_config') or str(mpn_specs['capacity_gb']) + 'GB'}")
        if has_spd and mpn_specs.get("speed_mt"):
            mpn_ov["speed_mt"] = mpn_specs["speed_mt"]
            mpn_desc_bits.append(f"{mpn_specs['speed_mt']} MT/s")
        if oem_timings:
            mpn_ov["timings"] = oem_timings
            mpn_ov["cas_latency"] = int(oem_timings.split("-")[0])
            mpn_desc_bits.append(oem_timings)
        elif has_cas and mpn_specs.get("cas_latency"):
            mpn_ov["cas_latency"] = mpn_specs["cas_latency"]
            mpn_desc_bits.append(f"CL{mpn_specs['cas_latency']}")

        if mpn_desc_bits:
            options.append({
                "id": "trust_mpn",
                "label": f"Trust OEM / MPN ({mpn}): {', '.join(mpn_desc_bits)}",
                "description": "Update listing specs to match manufacturer SKU / datasheet and mark resolved.",
                "overrides": mpn_ov,
            })

        # Option 2: Trust Retailer Title (optionally dropping wrong backfilled MPN if capacity conflicts)
        title_ov: Dict[str, Any] = {"action": "apply", "trust_title": True, "clear_warning": True}
        if has_cap:
            title_ov["clear_mpn"] = True
            title_label = "Trust Title kit specs & drop mismatched MPN"
            title_desc = f"Keep retailer title specs and remove conflicting MPN '{mpn}'."
        else:
            title_label = "Trust Retailer listing specs & dismiss warning"
            title_desc = "Keep current listing specs as advertised and clear the mismatch flag."
        options.append({
            "id": "trust_title",
            "label": title_label,
            "description": title_desc,
            "overrides": title_ov,
        })

    else:
        # Speed unit typo / Missing speed
        needed_info.append("Confirm rated DDR5 speed in MT/s (e.g. 5600 / 6000) and kit MPN.")
        m_ghz = re.search(r"\b(\d{4})\s*ghz\b", f"{title} {summary}", flags=re.I)
        m_comma = re.search(r"\b([4-9]),(\d{3})\b", f"{title} {summary}")
        cand_spd = None
        if m_ghz and int(m_ghz.group(1)) in SUPPORTED_SPEEDS:
            cand_spd = int(m_ghz.group(1))
        elif m_comma:
            val = int(m_comma.group(1) + m_comma.group(2))
            if val in SUPPORTED_SPEEDS:
                cand_spd = val
        elif mpn_specs.get("speed_mt"):
            cand_spd = mpn_specs["speed_mt"]

        cfg_hint = detected_kits[0] if detected_kits and detected_kits[0] in SUPPORTED_KITS else None
        if cand_spd:
            ov: Dict[str, Any] = {"action": "apply", "speed_mt": cand_spd, "clear_warning": True}
            if cfg_hint:
                ov["kit_config"] = cfg_hint
                ov["capacity_gb"] = _KIT_CAP_GB[cfg_hint]
            options.append({
                "id": f"use_speed_{cand_spd}",
                "label": f"Resolve speed as {cand_spd} MT/s" + (f" ({cfg_hint})" if cfg_hint else ""),
                "description": "Accept typo-corrected DDR5 transfer speed and promote listing.",
                "overrides": ov,
            })

    options.append({
        "id": "exclude",
        "label": "Exclude listing (wrong item / cannot verify)",
        "description": "Hide from price comparisons and mark excluded in resolutions DB.",
        "overrides": {"action": "exclude"},
    })

    color_check = analyze_ambiguous_color_match(amb_item, main_item=main_item)
    if color_check["status"] == "mismatch":
        needed_info.append(
            f"Confirm physical heatspreader/module colour ({color_check['summary']})."
        )
        if tailored_fix and "colour" not in tailored_fix.lower():
            tailored_fix = tailored_fix.rstrip(".") + "; confirm physical colour vs MPN."
    elif color_check["status"] == "unclear":
        needed_info.append(
            f"Confirm heatspreader/module colour ({color_check['summary']})."
        )

    return {
        "needed_info": needed_info,
        "suggested_fix": tailored_fix,
        "resolution_options": options,
        "color_check": color_check,
    }


def parse_resolution_note(
    note_text: str,
    amb_item: Any,
    main_item: Optional[Any] = None,
) -> Dict[str, Any]:
    """Inspect a user/vendor note to extract verified fields and determine if the issue is resolved."""
    text = clean_text(note_text)
    guidance = build_ambiguous_guidance(amb_item, main_item=main_item)
    if not text:
        return {
            "can_resolve": False,
            "action": "pending",
            "overrides": {},
            "matched_option_id": None,
            "diagnosis": "No note entered yet.",
        }

    low = text.lower()
    issue_type = str(_get_attr(amb_item, "issue_type", "") or "")
    summary = str(_get_attr(amb_item, "issue_summary", "") or "")

    # Check explicit exclusion directives first
    if re.search(r"\b(exclude|remove listing|wrong product|wrong item|discontinued|out of date|ignore listing|spares)\b", low):
        return {
            "can_resolve": True,
            "action": "exclude",
            "overrides": {"action": "exclude"},
            "matched_option_id": "exclude",
            "diagnosis": "Note requests excluding this listing from comparisons.",
        }

    overrides: Dict[str, Any] = {}
    findings: List[str] = []

    # 1. Extract explicit MPN
    found_mpn = extract_mpn(text)
    if not found_mpn:
        m_mpn = re.search(r"\bmpn\s*[:=]\s*([A-Z0-9-]{6,32})\b", text, flags=re.I)
        if m_mpn:
            found_mpn = m_mpn.group(1).upper()
    if found_mpn:
        overrides["mpn"] = found_mpn
        findings.append(f"MPN={found_mpn}")

    # 2. Extract explicit kit layout (e.g. 1x24GB, 2x16GB, 2x32GB)
    kit_info = detect_kit_config(text, allow_sodimm=False)
    if not kit_info:
        m_kit = re.search(r"\b([12])\s*[x×*]\s*(8|16|24|32|64)\s*(?:gb)?\b", low)
        if m_kit:
            cfg = f"{m_kit.group(1)}x{m_kit.group(2)}GB"
            if cfg in _KIT_CAP_GB:
                kit_info = (cfg, _KIT_CAP_GB[cfg])
    if kit_info:
        overrides["kit_config"] = kit_info[0]
        overrides["capacity_gb"] = kit_info[1]
        findings.append(f"kit={kit_info[0]}")

    # 3. Extract speed (MT/s or MHz)
    spd = extract_speed_mt(text, found_mpn)
    if not spd:
        m_spd = re.search(r"\b(?:speed|rate)\s*[:=]\s*(\d{4,5})\b", low)
        if m_spd and int(m_spd.group(1)) in SUPPORTED_SPEEDS:
            spd = int(m_spd.group(1))
    if spd in SUPPORTED_SPEEDS:
        overrides["speed_mt"] = spd
        findings.append(f"speed={spd} MT/s")

    # 4. Extract timings and/or CAS latency
    cas, full_tim = extract_timings(text, found_mpn)
    if full_tim and "-" in full_tim:
        overrides["timings"] = full_tim
        overrides["cas_latency"] = cas or int(full_tim.split("-")[0])
        findings.append(f"timings={full_tim}")
    elif cas is not None:
        overrides["cas_latency"] = cas
        findings.append(f"CL{cas}")

    # 5. Check intent phrases ("trust mpn", "trust title", "ignore mismatch")
    wants_trust_mpn = bool(
        re.search(r"\b(trust|use|follow|accept|confirm(?:ed)?)\s+(?:the\s+)?(?:mpn|oem|manufacturer|datasheet|spec db)\b", low)
        or re.search(r"\bmpn\s+(?:is\s+)?(?:correct|right|accurate|authoritative)\b", low)
    )
    wants_trust_title = bool(
        re.search(r"\b(trust|use|keep|follow|accept|confirm(?:ed)?)\s+(?:the\s+)?(?:title|listing|retailer)\b", low)
        or re.search(r"\b(?:title|listing)\s+(?:is\s+)?(?:correct|right|accurate)\b", low)
    )
    wants_clear_mpn = bool(re.search(r"\b(?:drop|clear|remove|wrong)\s+(?:the\s+)?mpn\b", low))
    wants_ignore_warn = bool(re.search(r"\b(ignore|dismiss|minor\s+typo|false\s+positive|ok\s+to\s+keep|resolved)\b", low))

    if wants_trust_mpn:
        overrides["trust_mpn"] = True
        findings.append("trust OEM/MPN")
    if wants_trust_title:
        overrides["trust_title"] = True
        findings.append("trust title")
    if wants_clear_mpn:
        overrides["clear_mpn"] = True
        findings.append("clear MPN")

    # Determine if extracted facts actually resolve this entry's issue type
    can_resolve = False
    matched_option_id: Optional[str] = None

    if issue_type == "Missing Module Layout":
        if "kit_config" in overrides:
            can_resolve = True
            matched_option_id = f"use_kit_{overrides['kit_config']}"
        elif found_mpn:
            ms = _decode_mpn_authoritative_specs(found_mpn)
            if ms.get("kit_config"):
                overrides["kit_config"] = ms["kit_config"]
                overrides["capacity_gb"] = ms["capacity_gb"]
                can_resolve = True
                matched_option_id = f"use_kit_{ms['kit_config']}"
    elif issue_type == "Conflicting Capacity":
        if "kit_config" in overrides:
            can_resolve = True
            matched_option_id = f"use_kit_{overrides['kit_config']}"
        elif wants_trust_title and guidance["resolution_options"]:
            first = guidance["resolution_options"][0]
            if first["id"].startswith("use_kit_"):
                overrides.update(first["overrides"])
                can_resolve = True
                matched_option_id = first["id"]
        elif wants_trust_mpn or found_mpn:
            ms = _decode_mpn_authoritative_specs(found_mpn or _get_attr(amb_item, "mpn"))
            if ms.get("kit_config"):
                overrides["kit_config"] = ms["kit_config"]
                overrides["capacity_gb"] = ms["capacity_gb"]
                can_resolve = True
                matched_option_id = f"use_kit_{ms['kit_config']}"
    elif issue_type == "MPN / Title Mismatch":
        if wants_trust_mpn or wants_trust_title or wants_ignore_warn:
            can_resolve = True
            matched_option_id = "trust_mpn" if wants_trust_mpn else "trust_title"
        else:
            needs_cap = "Capacity conflict:" in summary
            needs_spd = "Speed conflict:" in summary
            needs_tim = "Timings conflict:" in summary or "CAS conflict:" in summary
            if (
                (not needs_cap or "capacity_gb" in overrides or "kit_config" in overrides or "clear_mpn" in overrides)
                and (not needs_spd or "speed_mt" in overrides)
                and (not needs_tim or "timings" in overrides or "cas_latency" in overrides)
                and findings
            ):
                can_resolve = True
    else:
        if "speed_mt" in overrides:
            can_resolve = True
            matched_option_id = f"use_speed_{overrides['speed_mt']}"

    if can_resolve:
        overrides["action"] = "apply"
        overrides["clear_warning"] = True
        # Match against offered likely option overrides if applicable
        if matched_option_id:
            for opt in guidance["resolution_options"]:
                if opt["id"] == matched_option_id:
                    merged = dict(opt["overrides"])
                    merged.update(overrides)
                    overrides = merged
                    break
        diag = f"Resolved from note ({', '.join(findings)})."
        return {
            "can_resolve": True,
            "action": "apply",
            "overrides": overrides,
            "matched_option_id": matched_option_id,
            "diagnosis": diag,
        }

    if findings:
        missing_txt = "; ".join(guidance["needed_info"])
        diag = f"Note recorded ({', '.join(findings)}), still needed: {missing_txt}"
    else:
        diag = f"Note saved as pending — still needed: {'; '.join(guidance['needed_info'])}"
    return {
        "can_resolve": False,
        "action": "pending",
        "overrides": overrides,
        "matched_option_id": None,
        "diagnosis": diag,
    }


def _apply_overrides_to_listing(
    item: Any,
    overrides: Dict[str, Any],
    *,
    note_text: str = "",
    summary_label: str = "",
) -> None:
    """Apply resolved overrides onto a ``RamListing`` dataclass or serialized dict."""
    if overrides.get("clear_mpn"):
        _set_attr(item, "mpn", None)
        _set_attr(item, "mfg_url", None)
        _set_attr(item, "mfg_url_kind", None)
    elif overrides.get("mpn"):
        _set_attr(item, "mpn", overrides["mpn"])

    if overrides.get("kit_config") and overrides["kit_config"] in _KIT_CAP_GB:
        _set_attr(item, "kit_config", overrides["kit_config"])
        _set_attr(item, "capacity_gb", _KIT_CAP_GB[overrides["kit_config"]])
    elif overrides.get("capacity_gb"):
        _set_attr(item, "capacity_gb", int(overrides["capacity_gb"]))

    if overrides.get("speed_mt") and int(overrides["speed_mt"]) in SUPPORTED_SPEEDS:
        _set_attr(item, "speed_mt", int(overrides["speed_mt"]))

    if overrides.get("timings"):
        tim = str(overrides["timings"])
        _set_attr(item, "timings", tim)
        if "-" in tim:
            _set_attr(item, "cas_latency", int(tim.split("-")[0]))
        _set_attr(item, "timings_source", "Manual Note" if note_text else "OEM Resolution")
    elif overrides.get("cas_latency"):
        _set_attr(item, "cas_latency", int(overrides["cas_latency"]))

    spd_now = _get_attr(item, "speed_mt")
    cas_now = _get_attr(item, "cas_latency")
    if spd_now and cas_now:
        _set_attr(item, "latency_ns", compute_latency_ns(int(spd_now), int(cas_now)))

    if overrides.get("clear_warning", True):
        _set_attr(item, "mpn_warning", None)

    cur_mpn = _get_attr(item, "mpn")
    cur_title = _get_attr(item, "title", "") or ""
    if cur_mpn and not overrides.get("clear_mpn"):
        col, col_src, col_warn = extract_module_color(title=cur_title, mpn=cur_mpn)
        if col:
            _set_attr(item, "color", col)
            _set_attr(item, "color_source", col_src)
            _set_attr(item, "color_warning", col_warn)

    badge = "Note Resolved" if note_text else "Verified Override"
    _set_attr(item, "resolution_badge", badge)
    _set_attr(item, "resolution_note", summary_label or clean_text(note_text)[:140])


def _promote_ambiguous_to_listing(
    amb_item: Any,
    overrides: Dict[str, Any],
    *,
    note_text: str = "",
    summary_label: str = "",
) -> Optional[Dict[str, Any]]:
    """Convert an excluded ``AmbiguousListing`` into a main-list dict when resolved."""
    cfg = overrides.get("kit_config")
    if not cfg or cfg not in _KIT_CAP_GB:
        detected = list(_get_attr(amb_item, "detected_kits", ()) or ())
        cfg = detected[0] if detected and detected[0] in _KIT_CAP_GB else None
    if not cfg:
        return None

    title = str(_get_attr(amb_item, "title", "") or "")
    mpn = None if overrides.get("clear_mpn") else (overrides.get("mpn") or _get_attr(amb_item, "mpn"))
    if not mpn:
        mpn = extract_mpn(title)

    speed_mt = overrides.get("speed_mt") or _get_attr(amb_item, "speed_mt") or extract_speed_mt(title, mpn)
    if not speed_mt or int(speed_mt) not in SUPPORTED_SPEEDS:
        return None
    speed_mt = int(speed_mt)

    cas, timings = extract_timings(title, mpn)
    if overrides.get("timings"):
        timings = str(overrides["timings"])
        cas = int(timings.split("-")[0]) if "-" in timings else cas
    elif overrides.get("cas_latency"):
        cas = int(overrides["cas_latency"])
        if not timings:
            timings = f"CL{cas}"

    brand = _get_attr(amb_item, "brand", "Other") or extract_brand(title)
    color, color_src, color_warn = extract_module_color(title=title, mpn=mpn, brand=brand)
    rgb = "rgb" in title.lower() or "argb" in title.lower()
    listing = RamListing(
        title=title,
        retailer=str(_get_attr(amb_item, "retailer", "") or ""),
        source_id=str(_get_attr(amb_item, "source_id", "") or ""),
        price_gbp=float(_get_attr(amb_item, "price_gbp", 0.0) or 0.0),
        url=str(_get_attr(amb_item, "url", "") or ""),
        speed_mt=speed_mt,
        capacity_gb=_KIT_CAP_GB[cfg],
        kit_config=cfg,
        cas_latency=cas,
        timings=timings,
        timings_source="Manual Note" if note_text else "OEM Resolution",
        latency_ns=compute_latency_ns(speed_mt, cas),
        brand=brand,
        mpn=mpn,
        mfg_url=_get_attr(amb_item, "mfg_url"),
        mfg_url_kind=_get_attr(amb_item, "mfg_url_kind"),
        profile=extract_profile(title),
        rgb=rgb,
        color=color,
        color_source=color_src,
        color_warning=color_warn,
        stock_status=str(_get_attr(amb_item, "stock_status", "in_stock") or "in_stock"),
        stock_text=str(_get_attr(amb_item, "stock_text", "In Stock") or "In Stock"),
        scraped_at=_get_attr(amb_item, "scraped_at"),
    ).to_dict()
    _apply_overrides_to_listing(listing, overrides, note_text=note_text, summary_label=summary_label)
    return listing


def apply_resolutions_to_snapshot(
    listings: List[Any],
    ambiguous_listings: List[Any],
    *,
    db_path: Path = RESOLUTIONS_DB_PATH,
    db: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Attach guidance + saved notes to ambiguous entries and apply resolved/excluded overrides.

    Operates cleanly in-place on ``listings`` and ``ambiguous_listings`` lists (dicts or dataclasses).
    """
    loaded_db = db if db is not None else load_resolutions_db(db_path=db_path)
    entries: Dict[str, Dict[str, Any]] = loaded_db.get("entries") or {}

    main_by_key: Dict[str, List[Any]] = {}
    for item in listings:
        k = make_resolution_key(_get_attr(item, "source_id"), _get_attr(item, "url"))
        main_by_key.setdefault(k, []).append(item)

    excluded_keys: set[str] = set()
    newly_promoted: List[Any] = []

    for amb in ambiguous_listings:
        k = make_resolution_key(_get_attr(amb, "source_id"), _get_attr(amb, "url"))
        main_matches = main_by_key.get(k) or []
        lead_main = main_matches[0] if main_matches else None

        guidance = build_ambiguous_guidance(amb, main_item=lead_main)
        _set_attr(amb, "needed_info", guidance["needed_info"])
        _set_attr(amb, "suggested_fix", guidance["suggested_fix"])
        _set_attr(amb, "resolution_options", guidance["resolution_options"])
        c_chk = guidance.get("color_check") or {}
        _set_attr(amb, "color_check_status", c_chk.get("status", "unclear"))
        _set_attr(amb, "color_check_summary", c_chk.get("summary", ""))
        _set_attr(amb, "mpn_color", c_chk.get("mpn_color"))
        _set_attr(amb, "desc_color", c_chk.get("desc_color"))

        saved = entries.get(k)
        if not saved:
            _set_attr(amb, "note", "")
            _set_attr(amb, "resolution_status", "pending")
            _set_attr(amb, "resolved_option_id", None)
            _set_attr(amb, "resolution_diagnosis", "")
            continue

        note_text = str(saved.get("note") or "")
        action = str(saved.get("action") or "pending")
        sel_opt = saved.get("selected_option_id")
        overrides = dict(saved.get("overrides") or {})
        diagnosis = str(saved.get("diagnosis") or "")

        _set_attr(amb, "note", note_text)
        _set_attr(amb, "resolution_status", action)
        _set_attr(amb, "resolved_option_id", sel_opt)
        _set_attr(amb, "resolution_diagnosis", diagnosis)

        if action == "excluded":
            excluded_keys.add(k)
        elif action == "resolved":
            label = diagnosis or note_text or str(sel_opt or "Resolved")
            if main_matches:
                for m_item in main_matches:
                    _apply_overrides_to_listing(m_item, overrides, note_text=note_text, summary_label=label)
            else:
                promoted = _promote_ambiguous_to_listing(amb, overrides, note_text=note_text, summary_label=label)
                if promoted is not None:
                    if listings and not isinstance(listings[0], dict):
                        promoted_dc = RamListing(**{f: promoted[f] for f in RamListing.__dataclass_fields__ if f in promoted})
                        newly_promoted.append(promoted_dc)
                    else:
                        newly_promoted.append(promoted)

    if excluded_keys:
        listings[:] = [
            it for it in listings
            if make_resolution_key(_get_attr(it, "source_id"), _get_attr(it, "url")) not in excluded_keys
        ]
    if newly_promoted:
        listings.extend(newly_promoted)

    return loaded_db


def save_resolution_decision(
    *,
    source_id: str,
    url: str,
    amb_item: Any,
    main_item: Optional[Any] = None,
    mode: str = "note",
    note_text: str = "",
    option_id: Optional[str] = None,
    auto_apply: bool = True,
    db_path: Path = RESOLUTIONS_DB_PATH,
) -> Dict[str, Any]:
    """Evaluate a user note or selected likely resolution and persist it to ``data/ambiguous_resolutions.json``."""
    db = load_resolutions_db(db_path=db_path)
    entries: Dict[str, Dict[str, Any]] = db.setdefault("entries", {})
    key = make_resolution_key(source_id, url)
    prev = dict(entries.get(key) or {})
    guidance = build_ambiguous_guidance(amb_item, main_item=main_item)
    now = time.time()

    if mode == "reset":
        if key in entries:
            if note_text.strip():
                entries[key] = {
                    **prev,
                    "note": note_text.strip(),
                    "action": "pending",
                    "selected_option_id": None,
                    "overrides": {},
                    "diagnosis": "Re-opened as pending.",
                    "updated_at": now,
                }
            else:
                del entries[key]
            save_resolutions_db(db, db_path=db_path)
        return {
            "key": key,
            "action": "pending",
            "note": note_text.strip(),
            "selected_option_id": None,
            "diagnosis": "Resolution reset; listing returned to open ambiguous issues.",
            "can_resolve": False,
        }

    clean_note = (note_text or "").strip()
    if mode == "option" and option_id:
        chosen = next((o for o in guidance["resolution_options"] if o["id"] == option_id), None)
        if not chosen:
            return {"error": f"Unknown resolution option '{option_id}'"}
        ov = dict(chosen.get("overrides") or {})
        action = "excluded" if ov.get("action") == "exclude" else "resolved"
        diag = f"Applied selected resolution: {chosen['label']}"
        entries[key] = {
            "source_id": source_id,
            "retailer": _get_attr(amb_item, "retailer", ""),
            "url": url,
            "title": _get_attr(amb_item, "title", ""),
            "issue_type": _get_attr(amb_item, "issue_type", ""),
            "mpn": _get_attr(amb_item, "mpn"),
            "note": clean_note or prev.get("note", ""),
            "action": action,
            "selected_option_id": option_id,
            "overrides": ov,
            "diagnosis": diag,
            "updated_at": now,
        }
        save_resolutions_db(db, db_path=db_path)
        return {
            "key": key,
            "action": action,
            "note": entries[key]["note"],
            "selected_option_id": option_id,
            "diagnosis": diag,
            "can_resolve": True,
        }

    # Default mode == "note": parse note content and resolve if auto_apply & sufficient facts exist
    parsed = parse_resolution_note(clean_note, amb_item, main_item=main_item)
    if parsed["can_resolve"] and auto_apply:
        action = "excluded" if parsed["action"] == "exclude" else "resolved"
    else:
        action = "pending"

    entries[key] = {
        "source_id": source_id,
        "retailer": _get_attr(amb_item, "retailer", ""),
        "url": url,
        "title": _get_attr(amb_item, "title", ""),
        "issue_type": _get_attr(amb_item, "issue_type", ""),
        "mpn": _get_attr(amb_item, "mpn"),
        "note": clean_note,
        "action": action,
        "selected_option_id": parsed.get("matched_option_id") if action != "pending" else None,
        "overrides": parsed.get("overrides") or {},
        "diagnosis": parsed["diagnosis"],
        "updated_at": now,
    }
    save_resolutions_db(db, db_path=db_path)
    return {
        "key": key,
        "action": action,
        "note": clean_note,
        "selected_option_id": entries[key]["selected_option_id"],
        "diagnosis": parsed["diagnosis"],
        "can_resolve": parsed["can_resolve"],
    }


def _md_esc(text: Any) -> str:
    """Normalize whitespace and escape Markdown pipe characters for GFM table cells."""
    return " ".join(str(text if text is not None else "").split()).replace("|", "\\|")


def render_ambiguous_report_markdown(
    title: str,
    entries: List[Dict[str, Any]],
    *,
    main_by_key: Dict[str, Dict[str, Any]],
    scanned_at: str = "",
    companion_note: str = "",
) -> str:
    """Render an Ambiguous Descriptions Markdown report including MPN-vs-description colour verification."""
    from collections import Counter

    by_type = Counter(e.get("issue_type") or "Specification Issue" for e in entries)
    by_ret = Counter(e.get("retailer") or "Unknown" for e in entries)
    by_status = Counter(e.get("resolution_status") or "pending" for e in entries)
    by_col = Counter(e.get("color_check_status") or "unclear" for e in entries)

    status_bits = [f"`{by_status['pending']}` pending"]
    if by_status["resolved"]:
        status_bits.append(f"`{by_status['resolved']}` resolved")
    if by_status["excluded"]:
        status_bits.append(f"`{by_status['excluded']}` excluded")

    lines = [
        f"# {title}",
        "",
        f"- **Snapshot Timestamp:** `{scanned_at or 'unknown'}`",
        f"- **Entries Included:** **{len(entries)}** ({', '.join(status_bits)})",
        f"- **Colour Verification:** `{by_col['match']}` matched · `{by_col['mismatch']}` mismatch · `{by_col['unclear']}` unclear",
        "- **Resolutions Database:** [`data/ambiguous_resolutions.json`](../data/ambiguous_resolutions.json)",
        "- **Snapshot Source:** [`data/listings_snapshot.json`](../data/listings_snapshot.json)",
    ]
    if companion_note:
        lines.append(companion_note)

    lines.extend([
        "",
        "## Summary Breakdown",
        "",
        "| By Issue Type | Count | By Retailer | Count | By Colour Check | Count |",
        "| :--- | ---: | :--- | ---: | :--- | ---: |",
    ])
    type_rows = list(by_type.most_common())
    ret_rows = list(by_ret.most_common())
    col_rows = [(k.title(), v) for k, v in by_col.most_common()]
    max_r = max(len(type_rows), len(ret_rows), len(col_rows), 1)
    for i in range(max_r):
        t_lbl, t_cnt = type_rows[i] if i < len(type_rows) else ("", "")
        r_lbl, r_cnt = ret_rows[i] if i < len(ret_rows) else ("", "")
        c_lbl, c_cnt = col_rows[i] if i < len(col_rows) else ("", "")
        lines.append(f"| {t_lbl} | {t_cnt} | {r_lbl} | {r_cnt} | {c_lbl} | {c_cnt} |")

    lines.extend([
        "",
        "## Quick Index",
        "",
        "| # | Retailer | Issue Type | MPN | Colour Check | Price | Status | Entry |",
        "| ---: | :--- | :--- | :--- | :--- | ---: | :--- | :--- |",
    ])
    for idx, amb in enumerate(entries, start=1):
        mpn_s = f"`{amb['mpn']}`" if amb.get("mpn") else "*(missing)*"
        cst = amb.get("color_check_status") or "unclear"
        mcol = amb.get("mpn_color") or "?"
        dcol = amb.get("desc_color") or "?"
        if cst == "mismatch":
            col_cell = f"**Mismatch** (`{mcol}` vs `{dcol}`)"
        elif cst == "unclear":
            col_cell = f"Unclear (`MPN: {mcol}` · `Desc: {dcol}`)"
        else:
            col_cell = f"Matched (`{mcol}`)"
        ret = _md_esc(amb.get("retailer") or "")
        it = _md_esc(amb.get("issue_type") or "")
        st = amb.get("resolution_status") or "pending"
        ttl = _md_esc(amb.get("title") or "").replace("[", "\\[").replace("]", "\\]")
        lines.append(
            f"| {idx} | {ret} | {it} | {mpn_s} | {col_cell} | £{float(amb.get('price_gbp') or 0):.2f} | `{st}` | [{ttl}](#entry-{idx}) |"
        )

    lines.extend(["", "---", "", "## Detailed Entries", ""])
    for idx, amb in enumerate(entries, start=1):
        key = make_resolution_key(amb.get("source_id"), amb.get("url"))
        main_it = main_by_key.get(key)
        st = amb.get("resolution_status") or "pending"
        mpn_val = amb.get("mpn")
        mpn_line = f"`{mpn_val}`" if mpn_val else "*None detected*"
        if amb.get("mfg_url"):
            mpn_line += f" · Manufacturer Link: {amb['mfg_url']}"
        lines.append(f"<a id=\"entry-{idx}\"></a>")
        lines.append(f"### Entry {idx}: {amb.get('retailer')} — {amb.get('title')}")
        lines.append("")
        lines.append(f"- **Issue Type:** `{amb.get('issue_type')}` · **Status:** `{st}`")
        lines.append(
            f"- **Price & Stock:** **£{float(amb.get('price_gbp') or 0):.2f}** · {amb.get('stock_text') or 'In Stock'} · Brand: `{amb.get('brand') or 'Other'}`"
        )
        lines.append(f"- **Listing URL:** {amb.get('url')}")
        lines.append(f"- **MPN:** {mpn_line}")
        if main_it:
            h_s = f"{main_it['height_mm']} mm" if main_it.get("height_mm") is not None else "— mm"
            c_s = main_it.get("color") or "*(not detected)*"
            tim_s = f"{main_it.get('timings') or '—'} ({main_it.get('timings_source') or '—'})"
            prefix = "Promoted into main table: " if st == "resolved" else ""
            lines.append(
                f"- **Current Main-Table State:** {prefix}Kit `{main_it.get('kit_config')}`, Speed `{main_it.get('speed_mt')} MT/s`, Timings `{tim_s}`, Height `{h_s}`, Colour `{c_s}`"
            )
        else:
            lines.append("- **Current Main-Table State:** Excluded from main comparison table until resolved.")

        c_status = (amb.get("color_check_status") or "unclear").upper()
        lines.append(f"- **Colour Check (`{c_status}`):** {amb.get('color_check_summary') or ''}")

        contact_parts = []
        if amb.get("vendor_email"):
            contact_parts.append(f"Email: `{amb['vendor_email']}`")
        if amb.get("vendor_contact_url"):
            contact_parts.append(f"Support: {amb['vendor_contact_url']}")
        if amb.get("vendor_contact_method"):
            contact_parts.append(amb["vendor_contact_method"])
        if contact_parts:
            lines.append(f"- **Vendor Contact:** {' · '.join(contact_parts)}")
        lines.append("")
        lines.append(f"**Detected Conflict:** {amb.get('issue_summary') or ''}")
        lines.append("")
        lines.append(f"> {amb.get('issue_details') or ''}")
        lines.append("")
        if amb.get("needed_info"):
            lines.append("**Information Needed to Resolve:**")
            for n in amb["needed_info"]:
                lines.append(f"- {n}")
            lines.append("")
        lines.append(f"**Suggested Fix:** {amb.get('suggested_fix') or ''}")
        lines.append("")
        if amb.get("resolution_options"):
            lines.extend([
                "**Most Likely Resolutions:**",
                "",
                "| Option ID | Label | Effect |",
                "| :--- | :--- | :--- |",
            ])
            for opt in amb["resolution_options"]:
                lines.append(
                    f"| `{opt.get('id')}` | {_md_esc(opt.get('label'))} | {_md_esc(opt.get('description'))} |"
                )
            lines.append("")
        note_s = f"`{amb['note']}`" if amb.get("note") else "*(none)*"
        lines.append(f"- **Saved Note:** {note_s}")
        if amb.get("resolution_diagnosis"):
            opt_s = f"`{amb['resolved_option_id']}` — " if amb.get("resolved_option_id") else ""
            lines.append(f"- **Resolution Status Note:** {opt_s}{amb['resolution_diagnosis']}")
        lines.extend(["", "---", ""])
    return "\n".join(lines).rstrip() + "\n"


def write_ambiguous_reports(
    *,
    snapshot_path: Optional[Path] = None,
    resolutions_db_path: Path = RESOLUTIONS_DB_PATH,
    docs_dir: Optional[Path] = None,
) -> tuple[Path, Path]:
    """Regenerate ``AMBIGUOUS_DESCRIPTIONS_REPORT.md`` and ``AMBIGUOUS_DESCRIPTIONS_OVERCLOCKERS_UK.md``."""
    base_dir = Path(__file__).resolve().parent.parent
    snap_p = snapshot_path or (base_dir / "data" / "listings_snapshot.json")
    out_dir = docs_dir or (base_dir / "docs")
    raw = json.loads(snap_p.read_text(encoding="utf-8"))
    slot = (raw.get("sodimm_1") or raw.get("sodimm_0") or {}).get("data") or {}
    listings = [dict(x) for x in slot.get("listings") or []]
    ambs = [dict(x) for x in slot.get("ambiguous_listings") or []]
    apply_resolutions_to_snapshot(listings, ambs, db_path=resolutions_db_path)

    main_by_key: Dict[str, Dict[str, Any]] = {}
    for item in listings:
        k = make_resolution_key(item.get("source_id"), item.get("url"))
        main_by_key.setdefault(k, item)

    ocuk_entries = [a for a in ambs if a.get("source_id") == "overclockers"]
    other_entries = [a for a in ambs if a.get("source_id") != "overclockers"]

    other_path = out_dir / "AMBIGUOUS_DESCRIPTIONS_REPORT.md"
    ocuk_path = out_dir / "AMBIGUOUS_DESCRIPTIONS_OVERCLOCKERS_UK.md"

    other_md = render_ambiguous_report_markdown(
        "Ambiguous Descriptions Reference Report (Other Retailers)",
        other_entries,
        main_by_key=main_by_key,
        scanned_at=str(slot.get("scanned_at") or ""),
        companion_note=f"- **Overclockers UK Issues ({len(ocuk_entries)} entries separated out):** [`docs/AMBIGUOUS_DESCRIPTIONS_OVERCLOCKERS_UK.md`](AMBIGUOUS_DESCRIPTIONS_OVERCLOCKERS_UK.md)",
    )
    ocuk_md = render_ambiguous_report_markdown(
        "Ambiguous Descriptions Reference — Overclockers UK",
        ocuk_entries,
        main_by_key=main_by_key,
        scanned_at=str(slot.get("scanned_at") or ""),
        companion_note="- **Other Retailers Report:** [`docs/AMBIGUOUS_DESCRIPTIONS_REPORT.md`](AMBIGUOUS_DESCRIPTIONS_REPORT.md)",
    )
    out_dir.mkdir(parents=True, exist_ok=True)
    for target, content in ((other_path, other_md), (ocuk_path, ocuk_md)):
        tmp = target.with_suffix(".tmp")
        tmp.write_text(content, encoding="utf-8")
        tmp.replace(target)
    return (other_path, ocuk_path)
