const fs = require('fs');
const html = fs.readFileSync('index.html', 'utf8');
const m = html.match(/<script>([\s\S]*?)<\/script>/);
if (!m) { console.log('NO SCRIPT FOUND'); process.exit(1); }
try {
  new Function(m[1]);
  console.log('JS syntax: OK');
} catch (e) {
  console.log('JS ERROR:', e.message);
  process.exit(1);
}
const count = re => (html.match(re) || []).length;
console.log('div open/close:', count(/<div\b/g), count(/<\/div>/g));
console.log('section open/close:', count(/<section\b/g), count(/<\/section>/g));
console.log('aside open/close:', count(/<aside\b/g), count(/<\/aside>/g));
console.log('article open/close:', count(/<article\b/g), count(/<\/article>/g));
console.log('form open/close:', count(/<form\b/g), count(/<\/form>/g));
console.log('style open/close:', count(/<style\b/g), count(/<\/style>/g));
console.log('script open/close:', count(/<script\b/g), count(/<\/script>/g));
console.log('file size:', html.length, 'chars');
