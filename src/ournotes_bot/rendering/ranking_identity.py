"""Measured public ranking identities for the native PT and report tables."""
from .night_board import INK, MUTED, measure, wrap


def identity_layout(row, width, *, size=46):
    face = 116 if (row.get('favorite') or {}).get('art') else 0
    photo = 244 if row.get('thumbnail') else 0
    available = width - (face+20 if face else 0)
    uid = row.get('profileId')
    details = []
    if uid:
        details.append('ID ' + uid)
    if row.get('playerLevel'):
        details.append(f"等级 {row['playerLevel']}")
    if row.get('totalPower'):
        details.append(f"综合力 {row['totalPower']:,}")
    threshold = max([355] + [measure(v, 39)+8 for v in details])
    lowered = face and available < threshold
    stacked = photo and available-photo-22 < threshold
    if photo and not stacked:
        available -= photo+22
    text = [(v, size, INK, True) for v in wrap(row.get('name'), available, size, True)]
    name_count = len(text)
    if lowered:
        available = width
    line = ''
    for item in details:
        combined = (line + '  ' + item).strip()
        if line and measure(combined, 39)+5 > available:
            text.append((line, 39, MUTED, False))
            line = item
        else:
            line = combined
    if line:
        text.append((line, 39, MUTED, False))
    if lowered:
        height = max(face, name_count*(size+12)) + (len(text)-name_count)*51
    else:
        height = max(face, sum(n+12 for _, n, *_ in text), 108)
    if stacked:
        height += 150
    elif photo:
        height = max(height, 140)
    return height, face, photo, stacked, text, name_count if lowered else None


def draw_identity(c, art, row, box, x, right, cy):
    from .ranking_layout import card_face
    height, face, photo, stacked, text, lower = box
    center = cy-75 if stacked else cy
    if photo:
        art.paste(c, row['thumbnail'], x if stacked else right-photo,
                  cy+height/2-138 if stacked else cy-69, photo, 138)
    left = x
    if lower is not None:
        center -= (len(text)-lower)*51/2
    if face:
        card = row['favorite']
        card_face(c, card, 'avatar', card.get('id'), x, center-face/2, face, face, art,
                  level=card.get('level'), rank=card.get('rank'), growth=True)
        x += face + 20
    y = center - sum(n+12 for _, n, *_ in text[:lower])/2
    for i, (label, n, tone, bold) in enumerate(text):
        if i == lower:
            x = left
            y = center + max(face, sum(n+12 for _, n, *_ in text[:lower]))/2
        c.text(x, y+(n+12)/2, label, n, tone, bold)
        y += n+12
