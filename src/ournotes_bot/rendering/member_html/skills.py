from decimal import Decimal, InvalidOperation
from html import escape
from itertools import groupby
import re
from unicodedata import normalize

def signed_text(v, *, band_id=None):
    text=escape(v)
    text=text.replace('。达到 ', '。<br>达到 ')
    units=(r'LUCKY RUSH|(?:获得 )?LUCK pt|激奏 COMBO|LIFE [≥≤] [0-9]+|LIFE 门槛|PERFECT|GOOD|MyGO!!!!!'
           r'|(?:改为|提升|获得量) [+-]?[0-9]+(?:\.[0-9]+)?(?:%| ?pt)?|得分提升|提升至|得分加成|[0-9]+(?:\.[0-9]+)?(?: ?秒|%| ?pt)')
    if band_id == 5:
        units += r'|一家Dumb Rock!|成员的(?:表演|技巧|形象)值提升|抽选条累积量'
    return re.sub(units,r'<span class="keep">\g<0></span>',text).replace('\n', '<br>')

NOTE_COPY = {
    "zh": {
        "leader": "每编入 1 名非{color}属性成员，全体成员{stat}值额外提升 {step}%。",
        "count": "最多 {n} 名", "cap": "上限 {n}%", "sep": "，", "end": "。",
        "colors": ("绯红", "绀碧", "翡翠", "琉金", "紫苑"), "stats": ("技巧", "形象", "表演"),
        "normal": "通常", "life": "{s} 秒内得分提升", "threshold": "发动时",
        "perfect": "{s} 秒内，PERFECT 及以上得分提升", "until": ("出现 GOOD", "及以下判定前"),
        "lifeClause": "发动时 LIFE ≥ {n}，得分提升至", "perfectClause": "出现 GOOD 及以下判定前，提升至",
    },
    "ja": {
        "leader": "{color}以外のメンバーを1人編成するごとに、全員の{stat}が{step}%アップ。",
        "count": "最大{n}人", "cap": "上限{n}%", "sep": "、", "end": "。",
        "colors": ("紅", "紺碧", "翡翠", "山吹", "紫苑"), "stats": ("テクニック", "ビジュアル", "パフォーマンス"),
        "normal": "通常", "life": "{s}秒間スコアアップ", "threshold": "発動時",
        "perfect": "{s}秒間、PERFECT以上のスコアアップ", "until": ("GOOD以下を", "出すまで"),
    },
    "en": {
        "leader": "Each non-{color} member increases the whole band's {stat} by {step}%.",
        "count": "Up to {n} members", "cap": "{n}% cap", "sep": ", ", "end": ".",
        "colors": ("red", "blue", "green", "yellow", "purple"), "stats": ("technique", "visual", "performance"),
        "normal": "Normal", "life": "Score boost for {s}s", "threshold": "At activation",
        "perfect": "Score boost on PERFECT or better for {s}s", "until": ("Until GOOD", "or lower"),
    },
}


def percent(bp):
    whole, fraction = divmod(bp, 100)
    return f"{whole}.{fraction:02}".rstrip("0") if fraction else str(whole)


def clause(x, marked_condition=None, *, band_id=None):
    values = x.get("values")
    seq = ''
    if isinstance(values, list):
        cells = []
        for i, value in enumerate(values):
            style = "level full-duration" if band_id == 5 and i == len(values) - 1 and value == "全程" else "level"
            cells.append(f'<span class="{style}" data-level="{i + 1}">{escape(str(value))}</span>')
        seq = ''.join(cells)
    nums = f'<span class="sequence">{seq}</span>' if seq else ''
    label = f'<span class="duration-label">{escape(x["label"])}</span>' if x.get("label") else ''
    condition = signed_text(x.get("condition") or "", band_id=band_id)
    if band_id == 5:
        condition = re.sub(r'^(LUCK 激奏中，)(?=.)', r'<span class="skill-trigger">\1</span>', condition)
    if x.get("breakBefore"):
        condition = condition.replace(escape(x["breakBefore"]), '<br>'+escape(x["breakBefore"]), 1)
    if marked_condition is not None:
        condition = marked_condition
    return f'<p class="effect"><span class="condition">{condition}</span>{label}{nums}</p>'


def values_match(clause, values):
    displayed = clause.get("values")
    if not isinstance(values, list) or not isinstance(displayed, list) or len(displayed) != 5 or len(values) != 5:
        return False
    for text, number in zip(displayed, values):
        value = normalize("NFKC", str(text)).strip()
        if not value.endswith("%") or type(number) is not int or number < 0:
            return False
        try:
            if Decimal(value[:-1].strip()) != Decimal(number).scaleb(-2):
                return False
        except InvalidOperation:
            return False
    return True


def skill_effects(skill, note=None, *, band_id=None, language="zh"):
    clauses = skill.get("clauses") or []
    plain = '<div class="clauses">' + ''.join(clause(c, band_id=band_id) for c in clauses) + '</div>'
    copy = NOTE_COPY.get(language)
    if not copy or not isinstance(note, dict) or len(clauses) != 2 or any(c.get("label") for c in clauses):
        return plain
    kind = note.get("type")
    values = note.get("values")
    if not isinstance(values, list):
        return plain
    if kind == "memberStack" and band_id == 1 and note.get("band") == band_id:
        base = [c for c in clauses if c.get("values")]
        rest = [c for c in clauses if c.get("values") == [] and c.get("condition")]
        if (len(base) != 1 or len(rest) != 1 or len(values) != 1 or not values_match(base[0], values[0])
                or type(note.get("excluded")) is not int or not 1 <= note["excluded"] <= 5
                or type(note.get("stat")) is not int or note["stat"] not in (1001, 1002, 1003)
                or any(type(note.get(k)) is not int or note[k] <= 0 for k in ("count", "step"))):
            return plain
        count, step = note["count"], note["step"]
        body = copy["leader"].format(color=copy["colors"][note["excluded"]-1],
                                   stat=copy["stats"][note["stat"]-1001], step=percent(step))
        cap = copy["cap"].format(n=percent(count * step))
        limit = copy["count"].format(n=count)
        if rest[0]["condition"] != body + limit + copy["sep"] + cap + copy["end"]:
            return plain
        marked = (signed_text(body) + '<br><span class="limit-note"><span class="member-limit">'
                  + escape(limit) + '</span>' + escape(copy["sep"])
                  + '<span class="bonus-cap">' + signed_text(cap) + '</span></span>' + copy["end"])
        return '<div class="clauses">' + ''.join(clause(c, marked if c is rest[0] else None)
                                                 for c in clauses) + '</div>'
    if kind not in ("lifeScore", "perfectScore") or type(note.get("seconds")) is not int or note["seconds"] <= 0:
        return plain
    if len(values) != 2:
        return plain
    if kind == "lifeScore" and (type(note.get("threshold")) is not int or note["threshold"] < 0):
        return plain
    if kind == "lifeScore":
        expected = (copy["life"].format(s=note["seconds"]),
                    copy.get("lifeClause", "").format(n=note["threshold"]))
    else:
        expected = (copy["perfect"].format(s=note["seconds"]), copy.get("perfectClause", ""))
    if not all(expected):
        return plain
    for ordered in (clauses, clauses[::-1]):
        if all(c.get("condition") == text and values_match(c, row)
               for c, text, row in zip(ordered, expected, values)):
            break
    else:
        return plain
    labels = [escape(copy["normal"])]
    if kind == "lifeScore":
        threshold = note.get("threshold")
        labels.append(f'{escape(copy["threshold"])}<br><span class="keep">LIFE ≥ {threshold}</span>')
        rows = []
        for label, c in zip(labels, ordered):
            levels = ''.join(f'<span class="level">{escape(str(v))}</span>' for v in c["values"])
            rows.append(f'<div class="limits"><span class="threshold">{label}</span><span class="sequence">{levels}</span></div>')
        caption = escape(copy["life"].format(s=note["seconds"]))
        return (f'<div class="ladder" lang="{language}"><p class="condition shared-duration">{caption}</p>'
                + '<div class="ladder-rows">' + ''.join(rows) + '</div></div>')
    labels.append('<br>'.join(map(escape, copy["until"])))
    rows = []
    for label, c in zip(labels, ordered):
        cells = ''.join(f'<td><span class="level">{escape(str(v))}</span></td>' for v in c["values"])
        rows.append(f'<tr><th scope="row">{label}</th>{cells}</tr>')
    caption = escape(copy["perfect"].format(s=note["seconds"]))
    return (f'<table class="score-pair" lang="{language}"><caption class="condition">{caption}</caption>'
            '<colgroup><col><col span="5"></colgroup><tbody>' + ''.join(rows) + '</tbody></table>')

def title_text(title):
    # Let short phrases wrap at a comma before breaking a Chinese word.
    phrases = re.findall(r'[^，、]+[，、]?', title)
    if len(phrases) < 2 or ''.join(phrases) != title:
        return escape(title)
    return '<wbr>'.join(f'<span class="title-phrase">{escape(phrase)}</span>' for phrase in phrases)

def skill_name(skill, band):
    # Keep actual names intact. Mark only the natural break points inside them.
    band_phrase = re.escape(band)
    if band == "millsage" and skill.get("role") == "队长":
        band_phrase = r"(?:[^\s＆&]+\s*[＆&]\s*)?" + band_phrase
    # The narrow millsage window can break before the complete bracketed qualifier.
    trigger = ""
    if band != "millsage" and skill.get("role") == "队长":
        trigger = (r'|[&＆]?(?:演出|激奏)技能【[^】]+】'
                   r'|[&＆]?(?:绯红|琉金|翡翠|绀碧|紫苑)(?:表演|技巧|形象)值[,，]')
    units = re.compile(
        band_phrase + trigger + r'|&?(?:全部能力|表演|技巧|形象)值UP|&?激奏技能|激奏COMBO数'
        r'|抽选条|累积量UP|获得量UP|&?(?:翡翠|琉金)以外|【[^】]+】|[（(][^）)]+[）)]'
    )
    value = skill['name']
    pos = 0
    parts = []
    for match in units.finditer(value):
        parts.append(escape(value[pos:match.start()]))
        parts.append(f'<wbr><span class="keep">{escape(match.group())}</span>')
        pos = match.end()
    parts.append(escape(value[pos:]))
    return ''.join(parts)
def relation_name(title, group_ticket=False, *, keep_ticket=False):
    if group_ticket:
        suffix = re.search(r'(期间限定\s*)?((?:SSR|SR|R)\s*必得券招募)$', title)
        if suffix:
            qualifier = escape(suffix.group())
            if keep_ticket:
                qualifier = escape(suffix[1] or '') + f'<wbr><span class="ticket-type">{escape(suffix[2])}</span>'
            return (relation_name(title[:suffix.start()]) + '<wbr>'
                    + f'<span class="pool-qualifier">{qualifier}</span>')
    text = escape(title)
    phrases = r'#[A-Za-z0-9]+[～〜]?|(?:必得券|限定)?招募'
    return re.sub(phrases, r'<span class="keep">\g<0></span>', text)

NUMBER = re.compile(r"(\d+(?:\.\d+)?(?:%|秒|次|pt)?)")


def structure(text):
    return NUMBER.sub("\0", text)


def sections(descriptions, *, partial_tracks=True):
    groups = []
    for _, indices in groupby(range(5), key=lambda i: structure(descriptions[i])):
        levels = list(indices)
        sample = levels[-1]
        tokens = [NUMBER.split(descriptions[i]) for i in levels]
        varying = [i for i in range(1, len(tokens[0]), 2) if len({t[i] for t in tokens}) > 1]
        # When a sentence has two changing values, keep the whole sentence at each level.
        if any("\n" not in tokens[-1][field + 1] for field in varying[:-1]):
            for level in levels:
                groups.append(dict(sample=level + 1, parts=[
                    dict(before=descriptions[level], reading="", after="", values=[])]))
            continue
        # Keep each changing reading with its sentence, including its preceding condition.
        parts = []
        start = 0
        for pos, field in enumerate(varying):
            end = len(tokens[-1])
            if pos + 1 < len(varying):
                separator = tokens[-1][field + 1]
                cut = separator.find("\n")
                prefix = separator[:cut]
                tail = separator[cut + 1:]
                after = prefix
                end = field + 1
            else:
                after = "".join(tokens[-1][field + 1:])
            before = "".join(tokens[-1][start:field])
            values = [""] * 5
            for level, token in zip(levels, tokens):
                values[level] = token[field]
            parts.append(dict(before=before, reading=tokens[-1][field], after=after, values=values))
            if pos + 1 < len(varying):
                tokens[-1][end] = tail
                start = end
        if not varying:
            parts.append(dict(before=descriptions[sample], reading="", after="", values=[]))
        for level in levels:
            reconstructed = "\n".join(x["before"] + (x["values"][level] if x["values"] else "") + x["after"] for x in parts)
            if reconstructed != descriptions[level]:
                raise ValueError(f"Cannot reproduce source at level {level+1}")
        groups.append(dict(sample=sample + 1, parts=parts))
    if not partial_tracks and len(groups) > 1 and any(
            part["values"] for group in groups for part in group["parts"]):
        # Older filter-panel JS labels each numeric sequence from Lv.1,
        # regardless of its data-level. A partial track cannot be safely
        # delivered across a mixed Python/renderer deployment.
        return [dict(sample=i+1, parts=[dict(before=text, reading="", after="", values=[])])
                for i,text in enumerate(descriptions)]
    return groups


def contextual_clauses(texts, kind):
    """Only compact a whole verified five-level sentence shape; never infer values.

    A teammate cap and its independent attribute bonus are separate readings.
    Recognize the copy, not a list of card/skill IDs, and preserve each tier's
    authored decimal precision (the displayed per-person value need not be
    the displayed cap divided by the number of teammates).
    """
    if len(texts or ()) != 5 or not all(isinstance(t, str) and t for t in texts):
        return None
    pct = r"\d+(?:\.\d+)?%"
    if kind == "leader":
        definition = (r"(?P<first>每编入\s*1\s*名除自身外的[^%]+?成员[，,]\s*全体成员的(?:全部|全)能力值提升)"
                      rf"(?P<a>{pct})\s*[（(](?P<cap>最高|最大|上限)\s*(?P<b>{pct})[）)]\s*"
                      r"(?P<extra>并且[^%]+?成员的(?:全部|全)能力值提升)"
                      rf"(?P<c>{pct})(?P<end>[。.]?)")
        fields = (("first", "a", "每名队友"), ("cap", "b", "叠加上限"), ("extra", "c", "属性加成"))
    elif kind == "live":
        definition = (rf"(?P<first>[^%]+?得分提升)(?P<a>{pct})\s*[。；，,;]?\s*"
                      r"(?P<extra>仅由「[^」]+」成员编队时[，,]\s*得分提升(?:至)?)"
                      rf"(?P<b>{pct})(?P<end>[。.]?)")
        fields = (("first", "a", "通常"), ("extra", "b", "纯团"))
    else:
        return None
    matches = [re.fullmatch(definition, t.strip(), re.S) for t in texts]
    if not all(matches):
        return None
    # Any change in conditions or punctuation between levels is not a table.
    if any(len({m[part] for m in matches}) != 1 for part in (*[f[0] for f in fields], "end")):
        return None
    rows = []
    for caption, field, label in fields:
        condition = matches[-1][caption].replace("\n", "").strip()
        values = [m[field] for m in matches]
        if len(set(values)) == 1:
            condition += values[-1]
            values = []
        rows.append(dict(condition=condition, values=values, rowLabel=label))
    if matches[-1]["end"] and not rows[-1]["values"]:
        rows[-1]["condition"] += matches[-1]["end"]
    return rows


def gekisou_duration(texts):
    if not texts or len(texts) != 5:
        return None
    # Old and new pure-band variants differ only in their time window. Match
    # the whole prefix and retain the entire effect, including nested clauses.
    full = re.fullmatch(r"(JUST|LUCK|COMBO)激奏(?:全程|期间)(?:\s*[,，]\s*|\s*\n\s*)(.+)", texts[-1], re.S)
    if not full:
        return None
    prefix = full[1] + "激奏"
    effect = full[2].strip()
    values = []
    for text in texts[:-1]:
        duration = re.fullmatch(re.escape(prefix) + r"开始后(\d+(?:\.\d+)?秒)内(?:\s*[,，]\s*|\s*\n\s*)(.+)", text, re.S)
        if not duration or duration[2].strip() != effect:
            return None
        values.append(duration[1])
    return {"mode": prefix, "start": f"从{prefix}开始生效", "effect": effect, "values": [*values, "全程"]}


def original_effects(source):
    groups = []
    first = 1
    sections = source["groups"]
    for group in sections:
        sample = group["sample"]
        effects = []
        for part in group["parts"]:
            # Keep the actual wording, without a diagnostic "original" tag or
            # emergency yellow mark. Show only the levels in this group.
            reading = f'<span class="keep">{escape(part["reading"])}</span>' if part["reading"] else ''
            text = (escape(part["before"]) + reading + escape(part["after"])).replace("\n", "<br>")
            values = part["values"][first - 1:sample]
            cells = ''.join(f'<span class="level" data-level="{level}">{escape(v)}</span>'
                            for level, v in enumerate(values, first))
            style = f' style="grid-template-columns:repeat({len(values)},minmax(0,1fr))"' if values and len(values) != 5 else ''
            row = f'<span class="sequence"{style}>{cells}</span>' if cells else ''
            effects.append(f'<p class="effect"><span class="condition">{text}</span>{row}</p>')
        label = f'Lv.{first}' + (f'–{sample}' if sample != first else '')
        heading = f'<span class="source-level">{label}</span>' if len(sections) > 1 else ''
        groups.append(f'<div class="source-group" data-sample="{sample}">{heading}'
                      + ''.join(effects) + '</div>')
        first = sample + 1
    return '<div class="clauses">' + ''.join(groups) + '</div>'
