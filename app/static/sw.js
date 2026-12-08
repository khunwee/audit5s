/* 5S Vision service worker (รุ่น 1.11): เก็บหน้าที่ใช้หน้างานไว้ในเครื่อง เปิดได้แม้ไม่มีสัญญาณ
 * - หน้าแบบตรวจ ประเมินตัวเอง ติด Red Tag ถ่ายภาพ และหน้าแรก: ใช้ของจากเครือข่ายก่อน ไม่มีสัญญาณจึงใช้ฉบับที่เก็บไว้
 * - ไฟล์ /static และฟอนต์: ใช้ฉบับที่เก็บไว้ก่อน
 * การส่งข้อมูลตอนไม่มีสัญญาณจัดการโดยคิวใน app.js (IndexedDB) */
var VERSION = 'v1.11.0';
var PAGES = 'fives-pages-' + VERSION, ASSETS = 'fives-assets-' + VERSION;
var OFFLINE = ['/sheet', '/self', '/redtags/new', '/capture', '/assign', '/actions'];

self.addEventListener('install', function () { self.skipWaiting(); });
self.addEventListener('activate', function (e) {
  e.waitUntil(caches.keys().then(function (keys) {
    return Promise.all(keys.filter(function (k) { return k.indexOf(VERSION) < 0; }).map(function (k) { return caches.delete(k); }));
  }).then(function () { return self.clients.claim(); }));
});

function cacheFirst(req) {
  return caches.open(ASSETS).then(function (c) {
    return c.match(req).then(function (hit) {
      return hit || fetch(req).then(function (res) { if (res.ok || res.type === 'opaque') c.put(req, res.clone()); return res; });
    });
  });
}

function offlinePage() {
  var html = '<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
    + '<title>ไม่มีสัญญาณ</title><body style="font-family:sans-serif;padding:24px;line-height:1.6">'
    + '<h1>ไม่มีสัญญาณอินเทอร์เน็ต</h1><p>หน้านี้ยังไม่เคยเปิดบนเครื่องนี้ จึงไม่มีฉบับที่เก็บไว้</p>'
    + '<p>ครั้งหน้า เปิดหน้าแบบตรวจของพื้นที่ที่จะไปตรวจไว้ก่อนออกจากจุดที่มีสัญญาณ แล้วกรอกต่อได้แม้ไม่มีสัญญาณ</p>'
    + '<p><a href="javascript:location.reload()">ลองใหม่</a></p></body>';
  return new Response(html, { headers: { 'Content-Type': 'text/html; charset=utf-8' } });
}

function networkFirst(req) {
  return caches.open(PAGES).then(function (c) {
    var timeout = new Promise(function (_, rej) { setTimeout(function () { rej(new Error('timeout')); }, 9000); });
    return Promise.race([fetch(req), timeout]).then(function (res) {
      if (res.ok && !res.redirected && res.headers.get('content-type') && res.headers.get('content-type').indexOf('text/html') >= 0) {
        c.put(req, res.clone());
      }
      return res;
    }).catch(function () {
      return c.match(req).then(function (hit) {
        return hit || c.match(req, { ignoreSearch: true }).then(function (h2) { return h2 || offlinePage(); });
      });
    });
  });
}

self.addEventListener('fetch', function (e) {
  var req = e.request;
  if (req.method !== 'GET') return;
  var url = new URL(req.url);
  if (url.origin !== self.location.origin) {
    if (/fonts\.(googleapis|gstatic)\.com$/.test(url.hostname)) e.respondWith(cacheFirst(req));
    return;
  }
  if (url.pathname.indexOf('/static/') === 0) { e.respondWith(cacheFirst(req)); return; }
  if (req.mode === 'navigate') {
    var ok = url.pathname === '/' || OFFLINE.some(function (p) { return url.pathname.indexOf(p) === 0; });
    if (ok) e.respondWith(networkFirst(req));
  }
});
