function appendFilterDate(parent, label) {
  if (!label) return;
  const inTitle = parent.localName === 'h1';
  const date = document.createElement(inTitle ? 'span' : 'div');
  date.className = inTitle ? 'query-date' : 'date-filter';
  date.textContent = label;
  parent.append(date);
}
