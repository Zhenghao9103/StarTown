// Three-quarter view. Mirror horizontally for the return lane, keeping wheels below the body.
export function drawCar(canvas, red, reverse) {
  const g=canvas.getContext('2d');
  const colors = {k:'#171c29', w:'#394556', g:'#66859b', l:'#acc1cd', h:'#fff0c4', t:'#fa644c',
    a:red?'#fa9984':'#ffe18b', b:red?'#db4c4f':'#e7ab41', c:red?'#93313f':'#ab632d'};
  const rows = [
    '.....kkkkkkkkk..........',
    '....kaaaaaaaaak.........',
    '...kgbbbbbbbbbkgk.......',
    '..kwgbbbbbbbbbklgk......',
    '..kgwaaaaaaaaaklggk.....',
    '.kbgkkkkkkkkkkkggwwkkkk.',
    'kbbkwgggkwgggwkkwwkaaaak',
    'kbbkwwwgkwwwwwkbkkbbbbbk',
    'ktbkkkkkkkkkkkkbaaaaaaak',
    'ktccccccckccccccccccchhk',
    'kcckkkkcckccccckkkkccchk',
    '.kkkwwkkkkkkkkkkwwkkkkk.',
    '...kwwk........kwwk.....',
    '....kk..........kk......',
  ];
  if(reverse){g.translate(24,0);g.scale(-1,1);}
  rows.forEach((row,y)=>[...row].forEach((ch,x)=>{
    if(colors[ch]) {g.fillStyle=colors[ch];g.fillRect(x,y,1,1);}
  }));
}
