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
