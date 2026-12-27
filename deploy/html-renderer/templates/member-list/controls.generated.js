function appendFilterDate(parent, label) {
  if (!label) return;
  const inTitle = parent.localName === 'h1';
  const date = document.createElement(inTitle ? 'span' : 'div');
  date.className = inTitle ? 'query-date' : 'date-filter';
  date.textContent = label;
  parent.append(date);
}

function missionMark(mission, icons) {
  const mark = document.createElement('i');
  mark.className = 'mission';
  mark.dataset.kind = mission;
  mark.setAttribute('aria-label', mission);
  if (icons[mission]) {
    mark.style.setProperty('--art', 'url(' + icons[mission] + ')');
  } else {
    mark.textContent = mission[0];
  }
  return mark;
}
