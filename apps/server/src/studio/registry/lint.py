"""Registry lint: structural checks that schema validation alone can't express."""

from __future__ import annotations

import re
from datetime import date
from typing import TYPE_CHECKING

from studio.registry.mapping import load_hook
from studio.registry.schema import EnumParam, FloatParam, IntParam, ModelSpec, Route

if TYPE_CHECKING:
    from pathlib import Path

    from studio.director.library import DirectorLibrary
    from studio.registry.loader import Registry


COMFY_ADAPTERS = {"comfy_local", "runpod_comfy"}  # routes whose endpoint names a workflow template
PRICE_MAX_AGE_DAYS = 30  # a price checked longer ago than this is worth checking again (warning only)


def _check_workflows(spec: ModelSpec, route: Route, rwhere: str, dirs: tuple[Path, ...]) -> list[str]:
    """A ComfyUI route's template must exist, and every field the route sends must have an input in it."""
    from studio.providers.comfy_workflows import load_template

    errors: list[str] = []
    for mode_id, rm in route.modes.items():
        try:
            template = load_template(dirs, rm.endpoint)
        except (FileNotFoundError, ValueError) as exc:
            errors.append(f"{rwhere}: {exc}")
            continue
        mode = spec.mode(mode_id)
        sent = {route.map.prompt} if route.map.prompt and mode and mode.prompt != "none" else set()
        for p in spec.params_for(mode_id):
            entry = route.map.params.get(p.name)
            target = entry if isinstance(entry, str) else (entry.to if entry else (p.name if route.map.passthrough else None))
            if target:
                sent.add(target)
        for slot in mode.medias if mode else []:
            sent.add(rm.media.get(slot.role) or route.map.media.get(slot.role, slot.role))
        sent |= set(rm.fixed)
        for key in sorted(k for k in sent if k not in template.map.inputs):
            errors.append(f"{rwhere}: workflow {rm.endpoint} has no input for {key!r} (mode {mode_id})")
    return errors


def _lint_virtual(reg: Registry, spec: ModelSpec, where: str) -> list[str]:
    """A virtual model: every engine points at real base modes, and its params line up with what it offers."""
    from studio.director.library import FIELD_SECTIONS

    v = spec.virtual
    if v is None:
        return [f"{where}: kind virtual needs a `virtual` block (engines)"]
    errors = []
    if spec.routes:
        errors.append(f"{where}: a virtual model has no routes of its own; it runs on its engines'")
    if not v.engines:
        errors.append(f"{where}: no engines")
    engine_param = spec.param(v.engine_param)
    ids = [e.id for e in v.engines]
    if not isinstance(engine_param, EnumParam) or [str(o) for o in engine_param.options] != ids:
        errors.append(f"{where}: param {v.engine_param} must be an enum of the engine ids {ids}")
    mode_ids = {m.id for m in spec.modes}
    for engine in v.engines:
        if unknown := set(engine.modes) - mode_ids:
            errors.append(f"{where}: engine {engine.id} maps unknown modes {sorted(unknown)}")
        for mode_id in engine.modes:
            target = engine.target(mode_id)
            base = reg.model(target[0]) if target else None
            if base is None or target is None or base.mode(target[1]) is None:
                errors.append(f"{where}: engine {engine.id} mode {mode_id} -> {engine.modes[mode_id]!r} doesn't exist")
            elif base.kind == "virtual" or base.output_type != spec.output_type:
                errors.append(f"{where}: engine {engine.id} mode {mode_id} must run on a base {spec.output_type} model")
            elif target[0] not in spec.wraps:
                errors.append(f"{where}: engine {engine.id} uses {target[0]}, which `wraps` doesn't list")
    for mode_id in mode_ids:
        if not any(e.target(mode_id) for e in v.engines):
            errors.append(f"{where}: no engine can do mode {mode_id}")
    for name in v.director:
        p = spec.param(name)
        if name not in FIELD_SECTIONS:
            errors.append(f"{where}: director param {name!r} is not a shot direction field")
        elif not isinstance(p, EnumParam) or p.director != FIELD_SECTIONS[name]:
            errors.append(f"{where}: director param {name} must be `type: enum, director: {FIELD_SECTIONS[name]}`")
    return errors


def lint(reg: Registry) -> tuple[list[str], list[str]]:
    from studio.providers.comfy_workflows import workflow_dirs

    workflows = workflow_dirs(reg.user_files)
    errors: list[str] = []
    warnings: list[str] = []
    route_ids: set[str] = set()

    taken_over: dict[str, str] = {}  # a removed model's id -> the model that says it replaces it

    for spec in reg.models.values():
        where = f"model {spec.id}"
        for old in spec.replaces:  # warnings, so your own copy of a removed model never stops your files from loading
            if old in reg.models:
                warnings.append(f"{where}: replaces {old}, which is still here, so {old} runs itself")
            elif (first := taken_over.setdefault(old, spec.id)) != spec.id:
                warnings.append(f"{where}: replaces {old}, which {first} already does")
        if spec.kind == "virtual":
            errors.extend(_lint_virtual(reg, spec, where))
        mode_ids = {m.id for m in spec.modes}
        if len(mode_ids) != len(spec.modes):
            errors.append(f"{where}: duplicate mode ids")

        for p in spec.parameters:
            if p.modes and not set(p.modes) <= mode_ids:
                errors.append(f"{where}: param {p.name} references unknown modes {set(p.modes) - mode_ids}")
            if isinstance(p, EnumParam) and not p.options and not p.comfy_choices:  # those come from your ComfyUI
                errors.append(f"{where}: param {p.name} has no options")
            if isinstance(p, EnumParam) and p.default is not None and p.default not in p.options and not p.comfy_choices:
                errors.append(f"{where}: param {p.name} default {p.default!r} not in options")
            if isinstance(p, EnumParam) and (extra := set(p.labels) - {str(o) for o in p.options}):
                errors.append(f"{where}: param {p.name} labels unknown options {sorted(extra)}")
            if isinstance(p, EnumParam) and p.sizes and set(p.sizes) != {str(o) for o in p.options}:
                errors.append(f"{where}: param {p.name} needs a size for each of its options, and only those")
            if isinstance(p, EnumParam) and (extra := set(p.replaced.values()) - {str(o) for o in p.options}):
                errors.append(f"{where}: param {p.name} replaces with unknown options {sorted(extra)}")
            if isinstance(p, (IntParam, FloatParam)) and p.default is not None and not p.min <= p.default <= p.max:
                errors.append(f"{where}: param {p.name} default out of range")
        param_names = {p.name for p in spec.parameters}

        for mode in spec.modes:
            roles = [s.role for s in mode.medias]
            if len(roles) != len(set(roles)):
                errors.append(f"{where}: mode {mode.id} repeats a media role")
            live = [r for r in spec.routes if r.provider != "mock" and mode.id in r.modes]
            if not live and spec.status != "shutdown" and spec.kind != "virtual":
                warnings.append(f"{where}: mode {mode.id} has no live route (mock only)")

        for route in spec.routes:
            rwhere = f"{where} route {route.id}"
            if route.id in route_ids:
                errors.append(f"{rwhere}: duplicate route id")
            route_ids.add(route.id)
            if route.provider not in reg.providers:
                errors.append(f"{rwhere}: unknown provider {route.provider!r}")
            for hook in (route.transform, route.output.decode):
                if hook:
                    try:
                        load_hook(hook)
                    except (ImportError, AttributeError, ValueError):
                        errors.append(f"{rwhere}: hook {hook!r} can't be loaded")
            if not set(route.modes) <= mode_ids:
                errors.append(f"{rwhere}: unknown modes {set(route.modes) - mode_ids}")
            for name in route.map.params:
                if name not in param_names:
                    errors.append(f"{rwhere}: map references unknown param {name!r}")
            all_roles = {s.role for m in spec.modes for s in m.medias}
            for role in route.map.media:
                if role not in all_roles:
                    errors.append(f"{rwhere}: map references unknown media role {role!r}")
            if route.sunset and route.enabled:
                days = (route.sunset - date.today()).days
                if days <= 30:
                    when = f"retires it on {route.sunset} ({days} days)" if days > 0 else f"retired it on {route.sunset}"
                    warnings.append(f"{rwhere}: provider {when}")
            for mode_id, rm in route.modes.items():
                for name in re.findall(r"\{(\w+)\}", rm.endpoint):
                    if name not in param_names:
                        errors.append(f"{rwhere}: endpoint {rm.endpoint!r} uses unknown param {name!r}")
                mode = spec.mode(mode_id)
                for role in rm.media:
                    if mode and not mode.slot(role):
                        errors.append(f"{rwhere}: mode {mode_id} maps unknown media role {role!r}")
            provider = reg.providers.get(route.provider)
            if provider and provider.adapter in COMFY_ADAPTERS:
                errors.extend(_check_workflows(spec, route, rwhere, workflows))
            if route.provider != "mock":
                if route.pricing.verified is None:
                    errors.append(f"{rwhere}: pricing needs a `verified` date")
                elif route.enabled and not _free(route) and (age := overdue(route.pricing.verified)) is not None:
                    warnings.append(f"{rwhere}: price last checked {route.pricing.verified} ({age} days ago)")
                if spec.status == "shutdown" and route.enabled:
                    errors.append(f"{rwhere}: shut-down model must not have enabled routes")

        for ex in spec.examples:
            if ex.mode not in mode_ids:
                errors.append(f"{where}: example {ex.name} uses unknown mode {ex.mode}")
        if not spec.examples:
            warnings.append(f"{where}: no examples (contract/smoke tests skip it)")

    for provider in reg.providers.values():
        if provider.gpu_usd_per_hour:
            if provider.gpu_verified is None:
                warnings.append(f"provider {provider.id}: gpu_usd_per_hour has no `gpu_verified` date")
            elif (age := overdue(provider.gpu_verified)) is not None:
                warnings.append(f"provider {provider.id}: GPU prices last checked {provider.gpu_verified} ({age} days ago)")

    return errors, warnings


def lint_dialects(reg: Registry, lib: DirectorLibrary) -> list[str]:
    """Wording for one model family (`dialects` on a move, look or style) must name a dialect some model's prompt uses
    (or `default`), so a misspelt one isn't silently never read."""
    from studio.director.library import LOOK_SECTIONS

    used = {"default", *(s.prompt.dialect for s in reg.models.values())}
    return [f"director {section} {item.id}: dialect {d!r} isn't one any model's prompt uses"
            for section in ("moves", *LOOK_SECTIONS) for item in getattr(lib, section) for d in item.dialects
            if d not in used]


def overdue(verified: date) -> int | None:
    """Days since a price was checked, when that's past PRICE_MAX_AGE_DAYS."""
    days = (date.today() - verified).days
    return days if days > PRICE_MAX_AGE_DAYS else None


def _free(route: Route) -> bool:
    """Routes on your own machine cost nothing, so their price can't go stale."""
    return route.pricing.basis != "formula" and all(r.usd == 0 for r in route.pricing.rates)
