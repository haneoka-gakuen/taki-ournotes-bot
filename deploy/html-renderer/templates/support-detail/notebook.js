const notebook = (() => {
const escape = value => String(value).replace(/[&<>"']/g, ch => (
  {'&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;'}[ch]
));
const image = (name, cls, alt = '') =>
  `<img class="${cls}" src="${escape(asset(name))}" alt="${escape(alt)}">`;
const cell = (tag, value) => `<${tag}>${escape(value)}</${tag}>`;
const rankRow = values => `<tr>${values.map(value => cell('td', value)).join('')}</tr>`;
const rankHead = ranks => `<tr>${['留影 Rank', ...ranks].map(value => cell('th', value)).join('')}</tr>`;

function formatDescription(description) {
  const rawLines = description.split(/\r?\n/);
  const blocks = [];
  let inCond = false;
  for (const line of rawLines) {
    const marked = escape(line).replace(
      /(SUPER LUCKY|LUCKY|BAD|LIFE回复\d+|\d+(?:\.\d+)?(?:次|秒|%)|GREAT|PERFECT|GOOD)/g,
      match => {
        if (match.startsWith('LIFE回复')) {
          return `LIFE回复<b>${match.slice('LIFE回复'.length)}</b>`;
        }
        return `<b>${match}</b>`;
      }
    );
    const clauses = marked.split(/(?<=，)/u);
    const lineHtml = `<span>${clauses.map(clause => `<span class="clause">${clause}</span>`).join('')}</span>`;
    if (line.startsWith('若为「')) {
      inCond = true;
      blocks.push({cond: true, html: lineHtml});
    } else if (inCond) {
      blocks[blocks.length - 1].html += lineHtml;
    } else {
      blocks.push({cond: false, html: lineHtml});
    }
  }
  return blocks.map(b => b.cond ? `<div class="member-cond">${b.html}</div>` : `<div class="base-copy">${b.html}</div>`).join('');
}

function skillPanel(skill, mixed) {
  const suffix = skill.name.indexOf('（');
  const title = suffix < 0 ? escape(skill.name) :
    escape(skill.name.slice(0, suffix)) + '<span>' + escape(skill.name.slice(suffix)) + '</span>';
  const copy = formatDescription(skill.description);
  const copyHtml = mixed
    ? copy.replace(/演出技能|ライブスキル|LIVE Skill/g, '<span class="term">$&</span>')
    : copy;
  const rows = skill.rows.map(({label:before,values:v})=>({before,values:v.slice(0,-1),lv5:v[4],after:skill.name.startsWith("LIFE回复")?"LIFE":""})).map(row => ({
    row,
    lv5: row.lv5,
  }));
  const hasLv5 = rows.every(r => r.lv5 !== null);
  const sharedUnit = rows.every(r => r.row.after === 'LIFE') ? 'LIFE' : '';
  const heads = hasLv5 ? ['Lv.1', 'Lv.2', 'Lv.3', 'Lv.4', 'Lv.5'] : ['Lv.1', 'Lv.2', 'Lv.3', 'Lv.4'];
  const thead = `<thead><tr><th class="unit-head">${escape(sharedUnit)}</th>${heads.map((h, i) => `<th${hasLv5 && i === heads.length - 1 ? ' class="is-max"' : ''}>${h}</th>`).join('')}</tr></thead>`;
  const tbodyRows = rows.map(({row, lv5}) => {
    const unit = sharedUnit ? '' : (row.after || '');
    const vals = [...row.values.map(v => `${v}${unit}`)];
    if (hasLv5) vals.push(`${lv5}${unit}`);
    const tds = vals.map((v, i) => `<td${hasLv5 && i === vals.length - 1 ? ' class="is-max"' : ''}>${escape(v)}</td>`).join('');
    const label = mixed ? escape(row.before).replace(/^(JUST|COMBO)激奏/, '<span class="term">$&</span>') : escape(row.before);
    return `<tr><th scope="row">${label}</th>${tds}</tr>`;
  }).join('');
  const braceClass = rows.length > 1 ? ' has-brace' : '';
  const inTitle = mixed && rows.length === 1 && skill.name.includes(rows[0].row.before);
  const tierTable = `<table class="tier-table${braceClass}${inTitle ? ' named-effect' : ''}">${thead}<tbody>${tbodyRows}</tbody></table>`;
  return `<article data-role="${escape(skill.role)}">
    <div class="skillhead">${image(skill.icon,'icon')}<span class="role">${escape(skill.role)}</span><h3>${title}</h3>${skillId(skill.skillId)}</div>
    <div class="game-copy">${copyHtml}</div>${tierTable}</article>`;
}

function eventEntry(event, card) {
  const marks = event.targets.map(group => `<span>${escape(group.label)}${group.icons.map(icon => image(icon.image,'game-mark',icon.name)).join('')}</span>`).join('');
  const bonusCell = (value, column) => column === 0 && typeof value === 'object'
    ? `<span class="target-label">${escape(value.label)}${image(value.image, 'game-mark', value.name)}</span>`
    : escape(value);
  const bonusRows = event.bonuses.map((row, idx) =>
    `<tr class="${idx === 0 ? 'bonus-total' : 'bonus-sub'}">${row.map((value, ci) => `<td${ci === row.length - 1 ? ' class="is-max"' : ''}>${bonusCell(value, ci)}</td>`).join('')}</tr>`
  ).join('');
  return `<dd><div class="event-top"><div class="clipping">${image(event.banner,'banner',event.name)}</div>
    <div class="event-info"><div class="event-meta"><span class="relation-id">ID ${escape(event.id)}</span><h3>${escape(event.name)}</h3></div>
    <p class="targets">${marks}</p></div></div>
    <div class="event-readings"><p class="scope">${escape(event.scope)}</p><table class="levels">
    <tbody>${rankHead(card.ranks)}${bonusRows}</tbody></table></div></dd>`;
}

function relations(card) {
  const events = card.events.length ? `<div class="events"><dt>加成活动</dt>${card.events.map(e => eventEntry(e,card)).join('')}</div>` : '';
  const seen = new Set();
  const pools = card.gachas.filter(pool => {
    if (seen.has(pool.id)) return false;
    seen.add(pool.id);
    return true;
  });
  const idLabel = pool => `<span class="print-id relation-id">ID ${escape(pool.id)}</span>`;
  const rows = pools.map(pool => `<dd><div class="ticket-inner">
    ${image(pool.banner,'poolart',pool.name)}<div class="relation-caption"><h3>${escape(pool.name)}</h3>
    <div class="ticket-meta">${idLabel(pool)}${pool.role ? `<span class="print-role">${escape(pool.role)}</span>` : ''}</div></div></div></dd>`).join('');
  const gachas = rows ? `<div class="gachas"><dt><span>关联卡池</span></dt>${rows}</div>` : '';
  const wrap = body => body ? `<dl class="relations">${body}</dl>` : '';
  if (card.bandId === 0 && events && gachas) return {left: wrap(events), right: wrap(gachas)};
  return card.bandId === 0 ? {wide: wrap(events + gachas)} : {right: wrap(events + gachas)};
}

function mixedHeading(card) {
  // An older backend only sent the five-band heading, with no per-person band keys.
  const legacy = !card.lineup && card.bandIds.join(',') === '1,2,3,4,5';
  const groups = legacy ? card.bandIds.map(bandId => ({bandId, members: []})) : card.lineup;
  if (!Array.isArray(groups) || groups.length < 2 || groups.length !== card.bandIds.length ||
      new Set(card.bandIds).size !== groups.length) throw new Error('Incomplete mixed lineup');
  const stacked = groups.some(group => group.members.length > 1);
  const bands = groups.map(({bandId, members}, i) => {
    if (![1,2,3,4,5].includes(bandId) || bandId !== card.bandIds[i] ||
        (!legacy && !members.length)) throw new Error('Invalid mixed band');
    const logo = image(`wordmark-${bandId}.png`, 'wordmark');
    const names = members.map(name => `<span>${stacked ? escape(name) : escape(name).replace(' / ', '<br>')}</span>`).join('');
    return `<div data-band="${bandId}">${logo}<p>${names}</p></div>`;
  }).join('');
  const ungrouped = legacy ? `<p class="names">${card.members.map(escape).join('、')}</p>` : '';
  return `<div class="lineup${stacked ? ' stacked' : ''}">${bands}</div>${ungrouped}`;
}

function documentFor(card) {
  if (card.bandId !== 1 && card.bandId !== 0) throw new Error('Expected MyGO!!!!! or a mixed card');
  const hasRelations = card.events.length > 0 || card.gachas.length > 0;
  const members = card.members.map((name,i) => `<span>${escape(name)}${i < card.members.length-1 ? '、' : ''}</span>`).join('');
  const mixed = card.bandId === 0;
  const heading = mixed ? mixedHeading(card)
    : `<div class="member-heading">${image('wordmark-1.png','wordmark','MyGO!!!!!')}<p class="names">${members}</p></div>`;
  const emblem = mixed ? '' : image('band_Icon_mygo.png','emblem','MyGO!!!!!');
  const stats = card.stats.map(([level,...values]) =>
    `<tr><th scope="row">${escape(level)}</th>${values.map(value => cell('td',value)).join('')}</tr>`).join('');
  const {left = '', right = '', wide = ''} = relations(card);
  return `<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>${escape(card.title)}</title>
    <link rel="stylesheet" href="${mixed ? 'themes/mixed.css' : 'notebook/theme.css'}">
    <main class="foldsheet" data-band-id="${card.bandId}" data-has-relations="${hasRelations}">
    <section class="leaf left art-page"><header>${heading}</header>
    <div class="hero-print"><div class="photo-mount">
    <figure class="art">${image(card.art,'scene',card.title)}${image(card.frame,'frame')}${image(card.attribute.image,'attr',card.attribute.name)}${image(card.rarity.image,'rarity',card.rarity.name)}${emblem}</figure></div>
    <div class="print-title"><h1><span>${escape(card.title)}</span></h1><p lang="ja">${escape(card.originalTitle)}</p></div>
    <div class="meta"><span class="traits"><span class="card-id">ID ${escape(card.id)}</span><span class="category">${escape(card.category)}</span></span><span class="release-date">实装时间 ${escape(card.startDate)}</span></div></div>
    <div class="level-sheet"><section class="base-block"><h2>等级基础值</h2><table class="stats">
    <thead><tr>${['等级','表演','技巧','形象'].map(value => cell('th',value)).join('')}</tr></thead><tbody>${stats}</tbody></table></section>
    <div class="growth"><h2>留影培养</h2><table class="levels"><thead>${rankHead(card.ranks)}</thead>
    <tbody>${card.growth.map(rankRow).join('')}</tbody></table></div></div>${left}</section>
    <section class="leaf right lyric-page"><div class="skill-print intl-skills"><div class="sectionhead"><h2>支援技能<small class="skill-range">Lv.1 → 5</small></h2></div>
    ${card.skills.map(skill => skillPanel(skill, mixed)).join('')}</div>${right}</section>${wide}</main></html>`;
}


const modify=(html,c)=>{
  if (c.bandId === 0) return html;
  const extra='<link rel="stylesheet" href="fontsource/noto-sans-sc/wght.css"><style>@font-face{font-family:AlbumPen;font-weight:100 900;src:url("media/LXGWWenKai-Medium.ttf")} .tier-table td{white-space:nowrap} .game-copy .clause{white-space:normal}';
  return html.replace('<main ',extra+'</style><main ');
};

return model => modify(documentFor(model), model);
})();
