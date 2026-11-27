// Service worker do ERP. Gerado pelo servidor (versão {{ versao }}): guarda só os arquivos estáticos e a tela
// "sem conexão". As páginas com dados vêm sempre do servidor e nunca ficam guardadas no aparelho.
const CACHE = "erp-{{ versao }}";
const ARQUIVOS = {{ arquivos|tojson }};
const OFFLINE = {{ offline|tojson }};

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.addAll(ARQUIVOS)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (e) => {
  e.waitUntil(caches.keys()
    .then((nomes) => Promise.all(nomes.filter((n) => n.startsWith("erp-") && n !== CACHE).map((n) => caches.delete(n))))
    .then(() => self.clients.claim()));
});

self.addEventListener("fetch", (e) => {
  const req = e.request;
  if (req.method !== "GET") return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;
  if (req.mode === "navigate") {
    // página: sempre do servidor. Sem internet: o modo campo (guardado, sem dados da empresa) ou a tela "sem conexão"
    e.respondWith(fetch(req).then((r) => {
      if (r.ok && url.pathname === "/campo") caches.open(CACHE).then((c) => c.put("/campo", r.clone()));
      return r;
    }).catch(() => caches.match(url.pathname === "/campo" ? "/campo" : OFFLINE, { ignoreSearch: true })
      .then((r) => r || caches.match(OFFLINE))));
    return;
  }
  if (url.pathname.startsWith("/static/")) {
    // estilo, scripts e ícones: abre na hora com o guardado e atualiza por trás
    e.respondWith(caches.open(CACHE).then((c) => c.match(req).then((guardado) => {
      const rede = fetch(req).then((r) => { if (r.ok) c.put(req, r.clone()); return r; }).catch(() => guardado);
      return guardado || rede;
    })));
  }
});

// notificações (Web Push): mostra o aviso e, ao tocar, abre a tela certa do ERP
self.addEventListener("push", (e) => {
  let d = {};
  try { d = e.data ? e.data.json() : {}; } catch (x) { d = { texto: e.data ? e.data.text() : "" }; }
  e.waitUntil(self.registration.showNotification(d.titulo || "ERP", {
    body: d.texto || "", icon: "/static/app/icone-192.png", badge: "/static/app/favicon.png",
    tag: d.tag || undefined, renotify: Boolean(d.tag), data: { url: d.url || "/painel" }
  }));
});

self.addEventListener("notificationclick", (e) => {
  e.notification.close();
  const destino = new URL((e.notification.data && e.notification.data.url) || "/painel", self.location.origin).href;
  e.waitUntil(self.clients.matchAll({ type: "window", includeUncontrolled: true }).then((janelas) => {
    for (const j of janelas) {
      if (new URL(j.url).origin === self.location.origin && "focus" in j) { j.navigate(destino); return j.focus(); }
    }
    return self.clients.openWindow(destino);
  }));
});
