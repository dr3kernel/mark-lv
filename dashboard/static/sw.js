/**
 * J.A.R.V.I.S Service Worker — App Shell Cache
 *
 * Cacheia estritamente os ativos visuais públicos do App Shell para carregamento instantâneo.
 * NUNCA armazena rotas de API (/api/*), WebSockets (/ws/*), downloads de arquivos (/uploads/*)
 * ou requisições autenticadas por Bearer token, query param ou tickets temporários.
 */

const CACHE_NAME = 'jarvis-shell-v1';
const SHELL_ASSETS = [
  '/',
  '/static/crypto.js',
  '/static/icon-192.png',
  '/static/icon-512.png',
  '/manifest.json'
];

self.addEventListener('install', (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) => {
      return cache.addAll(SHELL_ASSETS);
    }).then(() => self.skipWaiting())
  );
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys().then((keys) => {
      return Promise.all(
        keys.filter((key) => key !== CACHE_NAME).map((key) => caches.delete(key))
      );
    }).then(() => self.clients.claim())
  );
});

self.addEventListener('fetch', (event) => {
  const req = event.request;
  const url = new URL(req.url);

  // 1. Apenas requisições GET podem ser avaliadas para cache
  if (req.method !== 'GET') {
    return;
  }

  // 2. NUNCA cachear rotas dinâmicas, APIs, WebSockets ou arquivos privados
  if (
    url.pathname.startsWith('/api/') ||
    url.pathname.startsWith('/ws') ||
    url.pathname.startsWith('/uploads/') ||
    url.pathname.startsWith('/auto-login')
  ) {
    return;
  }

  // 3. NUNCA cachear requisições contendo tokens de autorização ou tickets temporários
  if (req.headers.has('Authorization') || url.searchParams.has('token') || url.searchParams.has('ticket')) {
    return;
  }

  // 4. Stale-While-Revalidate para ativos do App Shell
  event.respondWith(
    caches.match(req).then((cachedResp) => {
      const fetchPromise = fetch(req).then((networkResp) => {
        // Se a resposta for válida (HTTP 200) e for um ativo do próprio domínio
        if (networkResp && networkResp.status === 200 && url.origin === self.location.origin) {
          const respClone = networkResp.clone();
          caches.open(CACHE_NAME).then((cache) => {
            cache.put(req, respClone);
          });
        }
        return networkResp;
      }).catch(() => {
        // Falha de rede: se offline e sem cache, retorna nada ou mantém o cache
        return cachedResp;
      });

      return cachedResp || fetchPromise;
    })
  );
});
