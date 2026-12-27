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

// Shared by the activity list and the event leaderboard. Callers pass escaped labels.
const photo=(src,alt='',cls='')=>src ? `<img src="${src}" alt="${alt}" class="${cls}">`:'<span class="unknown">暂无图像</span>'
const idTag=id=>`<b class="id">#${id}</b>`
const badge=v=>!v?'':`<span class="state ${v==='进行中'?'on':''}">${v || '状态未知'}</span>`
const logo=b=>b.src?photo(b.src,b.label,'band band'+b.id):'<span>'+b.label+'</span>'
const orb=(src,label)=>photo(src,label,'orb')
function eventDate(s,offset){
 if(!s)return '<span>时间未知</span>'
 return '<time datetime="'+s.replaceAll("/","-").replace(" ","T")+offset+'">'+s.slice(0,10)+'<b>'+s.slice(11)+'</b></time>'
}
function percent(n){
 return '<strong class="rate"><span>+</span>'+n+'<span>%</span></strong>'
}
function booster(items,cls,make,rate){
 if(!items.length)return ''
 return '<div class="'+cls+'">'+items.map(make).join('')+(rate==null?'':percent(rate))+'</div>'
}
function eventBoosts(groups){
 const boost=groups.map(b=>booster(b.items,b.type,b.type==='logos'?logo:a=>a.src?orb(a.src,a.label):'<span>'+a.label+'</span>',b.rate)).join('')
 return boost?'<div class="boost">'+boost+'</div>':''
}
function eventIntro(r,offset,extra=''){
 const title=r.title
 const bonuses=eventBoosts(r.boosters)
 const date=(v,k)=>'<div class="when"><span>'+k+'</span>'+eventDate(v,offset)+'</div>'
 const times='<div class="schedule">'+date(r.start,'开始')+date(r.end,'结束')+'</div>'
 const words='<div class="meta">'+idTag(r.id)+'<span>'+r.mode+'</span><span class="region">'+r.server+' <span>'+r.zone+'</span></span>'+badge(r.status)+extra+'</div>'+
  '<strong class="eventname" lang="'+(title===r.originalTitle?'ja':'zh-Hans')+'">'+title+'</strong>'
 const banner=r.banner||!r.ranking?photo(r.banner,r.title,'banner'):''
 const front=banner||bonuses?'<div class="front">'+banner+bonuses+'</div>':''
 return '<div class="intro">'+front+'<div class="desc">'+words+times+'</div></div>'
}
