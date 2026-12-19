// Runs before the Shrink page. The page is the same one as the website and the Mac helper's; the only thing the
// app changes is Half size: the page's /api/window request resizes this app's window directly, instead of the
// helper's AppleScript (so macOS never asks for Automation or Accessibility).
const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('shrinkApp', {
  info: ipcRenderer.sendSync('shrink-app-info'),
  sizeWindow: q => ipcRenderer.invoke('shrink-window', q),
});

function wrapFetch() {
  const real = window.fetch;
  window.fetch = function (input, init) {
    try {
      const url = new URL(typeof input === 'string' ? input : input.url, location.href);
      if (url.origin === location.origin && url.pathname === '/api/window') {
        return window.shrinkApp.sizeWindow(Object.fromEntries(url.searchParams))
          .then(r => new Response(JSON.stringify(r), { headers: { 'Content-Type': 'application/json' } }));
      }
    } catch (e) {}
    return real.apply(this, arguments);
  };
}
try { contextBridge.executeInMainWorld({ func: wrapFetch }); }
catch (e) { require('electron').webFrame.executeJavaScript('(' + wrapFetch + ')()'); }
