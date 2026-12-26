function appendFilterDate(parent, label) {
  if (!label) return;
  const inTitle = parent.localName === 'h1';
  const date = document.createElement(inTitle ? 'span' : 'div');
  date.className = inTitle ? 'query-date' : 'date-filter';
  date.textContent = label;
  parent.append(date);
}

const difficultySlots = [
  {name: 'EASY', tone: 'ez'},
  {name: 'NORMAL', tone: 'nm'},
  {name: 'HARD', tone: 'hd'},
  {name: 'EXPERT', tone: 'ex'},
];

function difficultyStrip(levels, view) {
  const list = view === 'list';
  const cells = difficultySlots.map(({name, tone}, i) => {
    const level = levels?.[i] ?? (list ? '—' : '未知');
    const value = list ? `<b>${level}</b>` : level;
    return `<div class="${tone}" aria-label="${name} ${level}">${value}</div>`;
  });
  return `<div class="grades">${cells.join('')}</div>`;
}
