"""Verified Lv.1–5 readings for the themed sheets and the Pillow fallback."""
from .labels import label


def band_rows(meta, entry, locale="zh"):
    """Identify an effect by its captured mechanics, independent of the language of the copy."""
    fact = entry and entry.get("fact")
    if not fact:
        return None
    levels = meta.get("conditional_skill_levels", {}).get(fact.kind, ())
    if (len(levels) != 5 or levels[-1] != fact
            or any(not item or (item.kind, item.id, item.effect, item.targets, item.band_id) !=
                   (fact.kind, fact.id, fact.effect, fact.targets, fact.band_id) for item in levels)):
        return None

    def row(title, reading):
        return dict(label=label(title, locale), values=[reading(item) for item in levels])

    seconds = label("秒", locale)
    if fact.song_bonus:
        if fact.kind == "supportSkill" and fact.effect == "延长":
            return [row("其他曲", lambda v: f"{v.base:g}{seconds}"),
                    row("指定曲", lambda v: f"{v.maximum:g}{seconds}")]
        if (fact.kind == "gekisouSupportSkill" and fact.effect == "叠分"
                and all(len(v.increments or ()) == 2 for v in levels)):
            # The full effect already gives constant per-hit gains. Keep the
            # original table convention of showing only changing parameters.
            rows = []
            if len({v.increments for v in levels}) > 1:
                rows.extend([row("其他曲", lambda v: f"+{v.increments[0]:g}%"),
                             row("指定曲", lambda v: f"+{v.increments[1]:g}%")])
            rows.append(row("累计上限", lambda v: f"{v.maximum:g}%"))
            return rows
    if fact.kind in ("supportSkill", "gekisouSupportSkill") and fact.band_id and not fact.song_bonus:
        if fact.effect == "转J" and all(v.perfect_counts for v in levels):
            return [row("通常", lambda v: f"{v.perfect_counts[0]}P"),
                    row("指定团", lambda v: f"{v.perfect_counts[1]}P")]
        if fact.effect == "保连" and all(v.duration is not None for v in levels):
            return [row("持续时间", lambda v: f"{v.duration:g}{seconds}" if v.duration else label("全程", locale))]
        if fact.effect in ("转G", "免伤", "回槽"):
            unit = label(fact.unit, locale)
            return [row("通常", lambda v: f"{v.base:g}{unit}"),
                    row("指定团", lambda v: f"{v.maximum:g}{unit}")]
    if (fact.kind == "leaderSkill" and fact.stats == ("All",) and any(t == "同团" for t, _ in fact.targets)
            and all(v.teammate_limit and v.teammate_limit > 0 for v in levels)):
        rows = [row("每名队友", lambda v: f"{v.base / v.teammate_limit:g}%"),
                row("叠加上限", lambda v: f"{v.base:g}%")]
        if len({v.maximum - v.base for v in levels}) > 1:
            rows.append(row("同色加成", lambda v: f"{v.maximum - v.base:g}%"))
        return rows
    if fact.kind == "liveSkill" and fact.effect == "分" and fact.band_id:
        return [row("混团", lambda v: f"{v.base:g}%"), row("纯团", lambda v: f"{v.maximum:g}%")]
    if fact.kind == "gekisouSkill" and fact.effect == "纯团" and all(v.duration is not None for v in levels):
        return [row("持续时间", lambda v: f"{v.duration:g}{seconds}" if v.duration else label("全程", locale))]
    return None
