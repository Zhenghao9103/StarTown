import { drawCar } from './sprites.js';
import { ACTIONS, STAGES, NUMS, PILL } from './town-data.js';
export { PILL };

const $ = id => document.getElementById(id);
const stations = [[294,375,'#74ffd2'],[492,228,'#ff95cc'],[731,164,'#ffdb79'],
  [1006,106,'#ffdb79'],[1278,225,'#87efff']];
const lots = [[240,725,612],[410,789,660],[543,697,557],[738,685,548],[895,730,607],
  [1016,665,552],[1185,634,530],[1358,676,561],[1463,588,451]];

function pin(parent, tag, cls, x, y, text = '') {
  const el = document.createElement(tag);
  el.className = cls;
  el.textContent = text;
  el.style.left = x / 16.72 + '%';
  el.style.top = y / 9.41 + '%';
  parent.append(el);
  return el;
}

// Sample paths in artwork coordinates. Only the small sprites move.
function traffic(map) {
  const road = 'M596 545 L1060 505 L1425 462';
  const avenue = 'M1548 688 L1120 733 L673 794 L490 812';
  return [[road,16,2,'car'],[road,16,10,'car red'],
    [avenue,18,6,'car red'],[avenue,18,14,'car'],['M708 701 L793 691',45,12,'walker'],
    ['M1113 635 L1136 683',32,8,'walker']].map(([d,period,delay,cls]) => {
    const path = document.createElementNS('http://www.w3.org/2000/svg','path');
    path.setAttribute('d',d);
    const len = path.getTotalLength();
    const car = cls.startsWith('car');
    const sprite = pin(map,car?'canvas':'i',cls,0,0);
    if (car) {
      sprite.width = 24;
      sprite.height = 14;
      drawCar(sprite,cls.includes('red'),d===avenue);
    }
    return time => {
      const u = ((time + delay + period) % period) / period;
      const p = path.getPointAtLength(u*len), q = path.getPointAtLength(u*len+1);
      const angle = cls === 'walker' ? 0 : Math.atan2(q.y-p.y,q.x-p.x) + (d===avenue?Math.PI:0);
      sprite.style.transform = 'translate(' + p.x/16.72 + 'cqw,' + p.y/9.41 + 'cqh) rotate(' + angle + 'rad)';
      sprite.style.opacity = Math.min(1,u*32,(1-u)*32);
    };
  });
}

export class World {
  constructor(stage, labels, {onAction,onConfig}) {
    const map = this.map = document.createElement('div');
    map.className = 'valley';
    stage.append(map);
    map.append(labels);
    this.girl = pin(map,'div','host',296,332);
    this.girl.setAttribute('aria-hidden','true');
    this.move = traffic(map);
    for (const [i,[x,y]] of [[827,364],[865,304],[763,359],[1281,332],[550,388],[734,605],[487,38],[1132,52],[255,86]].entries()) {
      pin(map,'i','twinkle',x,y).style.animationDelay = -i*.73+'s';
    }
    for (const x of [693,1320,1380]) pin(map,'i','steam',x,x===693?210:534);
    for (const x of [305,338,713,943,1450,1551]) {
      pin(map,'i','petal',x,x===943?160:240).style.animationDelay = -(x%7)+'s';
    }
    this.stops = STAGES.map((label,i) => {
      const [x,y,color] = stations[i];
      const el = pin(labels,'div','stop',x,y,'0'+(i+1)+' │ '+label);
      el.style.setProperty('--tone',color);
      el.append(document.createElement('small'));
      return el;
    });
    this.keys = ACTIONS.map(([key,name,hint],i) => {
      const [x,y,roof] = lots[i];
      const el = pin(labels,'button','lot',x,y,name);
      el.dataset.action = key;
      el.title = hint;
      el.style.setProperty('--roof',(y-roof)/16.72+'cqw');
      el.style.setProperty('--tone',i<3?'#ff9edc':i===6?'#ffa8a8':'#88eeff');
      el.onclick = () => onAction(key);
      return el;
    });
    this.config = Array.from({length:3},() => {
      const el = document.createElement('button');
      el.className = 'sign--config';
      el.onclick = () => onConfig(el);
      $('settings').append(el);
      return el;
    });
    $('progress').innerHTML = '<div class="bubble"><div class="st"></div><div class="steps"></div></div>';
    this.steps = STAGES.map((name,i) => {
      const el = document.createElement('span');
      el.textContent = NUMS[i]+name;
      document.querySelector('.steps').append(el);
      return el;
    });
    $('readout').innerHTML = '<div class="ribbon"><div class="tele"></div><div class="note"></div></div>';
    this.resetView();
    stage.onwheel = e => {
      if (e.ctrlKey) return;
      e.preventDefault();
      const ratio = Math.min(2.5,Math.max(1,this.zoom * Math.exp(-e.deltaY*.001))) / this.zoom;
      this.zoom *= ratio;
      this.pan(this.x*ratio+(e.clientX-innerWidth/2)*(1-ratio),this.y*ratio+(e.clientY-innerHeight/2)*(1-ratio));
    };
    stage.onpointerdown = e => {
      if (this.zoom === 1 || e.target.closest('button')) return;
      stage.setPointerCapture(e.pointerId);
    };
    stage.onpointermove = e => {
      if (stage.hasPointerCapture(e.pointerId)) this.pan(this.x+e.movementX,this.y+e.movementY);
    };
    addEventListener('resize',()=>this.resetView());
    this.reduce = matchMedia('(prefers-reduced-motion: reduce)');
    this.reduce.onchange = ()=>this.animate();
    document.addEventListener('visibilitychange',()=>this.animate());
    this.visible = true;
  }

  setHover() {}
  resetView() { this.map.parentElement.scrollLeft = 0; this.zoom = 1; this.pan(0,0); }
  pan(x,y) {
    const limit = (v,size) => Math.sign(v)*Math.min(Math.abs(v),size*(this.zoom-1)/2);
    this.x = limit(x,this.map.offsetWidth);
    this.y = limit(y,this.map.offsetHeight);
    this.map.style.transform = 'translate('+this.x+'px,'+this.y+'px) scale('+this.zoom+')';
  }
  set visible(value) { this.shown = value; this.animate(); }
  animate() {
    clearInterval(this.timer);
    if (!this.shown || document.hidden || this.reduce.matches) return;
    this.timer = setInterval(()=>{
      const t = performance.now()/1000;
      this.move.forEach(draw=>draw(t));

    },66);
  }

  setView(v) {
    this.girl.classList.toggle('working',['抢卡中','部署中','上传中'].includes(v.state));
    this.girl.classList.toggle('happy',v.state==='运行中');
    const stage = v.state==='运行中'?5:v.stage||0;
    this.keys.forEach((el,i)=>el.disabled = !v.buttons?.[ACTIONS[i][0]]);
    this.stops.forEach((el,i)=>{
      const mode = i+1===stage?'cur':i<stage?'done':'todo';
      el.className = 'stop '+mode;
      this.steps[i].className = 's '+mode;
      el.lastChild.textContent = !i ? v.qualifications||'' :
        i===3 && v.weights_total && stage===4 ? (v.weights_done||0)+' / '+v.weights_total : '';
    });
    document.querySelector('.st').textContent = v.state;
    document.querySelector('.tele').textContent = v.telemetry||'';
    document.querySelector('.note').textContent = v.notice||'';
    const c = v.config||{};
    this.config[0].textContent = c.unlimited?'☑ 不限时一直抢':'☐ 不限时 · 等 '+c.minutes+' 分钟';
    this.config[1].textContent = '重试间隔 '+c.interval;
    this.config[2].textContent = '预设 '+c.preset;
  }
}
