from __future__ import annotations

import json


def build_injection_snippet(
    username: str,
    current_backend: str,
    available_backends: list[str],
    tracking_endpoint: str = "/X-My-Backend/def/tracker-ws",
) -> str:
    ui_backends = ["def"] + [b for b in available_backends if b != "def"]
    payload = {
        "username": username,
        "current_backend": current_backend,
        "available_backends": ui_backends,
        "tracking_endpoint": tracking_endpoint,
    }
    data_json = json.dumps(payload)

    return f"""
<div id="pyrouter-overlay"></div>
<script>
(function() {{
  let isTopWindow = false;
  try {{
    isTopWindow = window.top === window.self;
  }} catch (_err) {{
    isTopWindow = false;
  }}

  if (window.__pyrouterOverlayBootstrapped) {{
    return;
  }}
  window.__pyrouterOverlayBootstrapped = true;

  const cfg = {data_json};
  const storageKey = "pyrouter.backend";
  const state = {{
    backend: null,
    trackerWs: null,
    trackerTimer: null,
  }};

  function trackerPayload() {{
    return JSON.stringify({{
      type: "set-backend",
      backend_id: getBackend(),
      page: window.location.pathname,
      when: Date.now()
    }});
  }}

  function validBackend(candidate) {{
    return cfg.available_backends.indexOf(candidate) !== -1;
  }}

  function chooseInitialBackend() {{
    const stored = window.sessionStorage.getItem(storageKey);
    if (validBackend(stored)) return stored;
    return "def";
  }}

  function getBackend() {{
    if (!state.backend) {{
      state.backend = chooseInitialBackend();
      window.sessionStorage.setItem(storageKey, state.backend);
    }}
    return state.backend;
  }}

  function setBackend(backend) {{
    if (!validBackend(backend)) return;
    state.backend = backend;
    window.sessionStorage.setItem(storageKey, backend);
    const status = document.getElementById("pyrouter-current-backend");
    if (status) status.textContent = backend;
    rewriteExistingIframes();
    sendTrackerUpdate();
  }}

  function ensureOverlay() {{
    if (!isTopWindow) return;
    const roots = Array.from(document.querySelectorAll("#pyrouter-overlay"));
    const root = roots.length ? roots[0] : null;
    if (!root) return;
    // Remove any duplicate placeholder roots injected by repeated HTML rewrites.
    for (let i = 1; i < roots.length; i += 1) {{
      try {{ roots[i].remove(); }} catch (_err) {{}}
    }}

    const existingCards = Array.from(document.querySelectorAll("#pyrouter-overlay-card"));
    for (let i = 1; i < existingCards.length; i += 1) {{
      try {{ existingCards[i].remove(); }} catch (_err) {{}}
    }}

    if (existingCards.length && existingCards[0].parentElement === root) {{
      const status = document.getElementById("pyrouter-current-backend");
      if (status) status.textContent = getBackend();
      const userNode = document.getElementById("pyrouter-user");
      if (userNode) userNode.textContent = cfg.username;
      const selectNode = document.getElementById("pyrouter-backend-select");
      if (selectNode) selectNode.value = getBackend();
      return;
    }}

    const current = getBackend();
    const options = cfg.available_backends.map((backend) => {{
      const selected = backend === current ? " selected" : "";
      return `<option value="${{backend}}"${{selected}}>${{backend}}</option>`;
    }}).join("");

    root.innerHTML = `
      <style>
        #pyrouter-overlay-card {{
          position: fixed;
          top: 12px;
          right: 12px;
          z-index: 2147483000;
          background: rgba(22, 26, 34, 0.95);
          color: #f2f6ff;
          font-family: ui-sans-serif, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
          border-radius: 8px;
          border: 1px solid rgba(255,255,255,0.2);
          box-shadow: 0 8px 24px rgba(0,0,0,0.25);
          padding: 8px 10px;
          min-width: 210px;
          font-size: 12px;
        }}
        #pyrouter-overlay-card label {{ display:block; margin-top:4px; margin-bottom:2px; }}
        #pyrouter-overlay-card select {{ width: 100%; padding: 2px 4px; }}
        #pyrouter-route-btn {{
          margin-top: 8px;
          width: 100%;
          padding: 6px 8px;
          border: 1px solid rgba(255,255,255,0.25);
          border-radius: 6px;
          background: #0f766e;
          color: #ffffff;
          cursor: pointer;
          font-size: 12px;
        }}
      </style>
      <div id="pyrouter-overlay-card">
        <div><strong>pyrouter</strong></div>
        <div>User: <span id="pyrouter-user"></span></div>
        <div>Backend: <span id="pyrouter-current-backend"></span></div>
        <label for="pyrouter-backend-select">Select backend</label>
        <select id="pyrouter-backend-select">${{options}}</select>
        <button id="pyrouter-route-btn" type="button">Route</button>
      </div>
    `;

    const userNode = document.getElementById("pyrouter-user");
    const backendNode = document.getElementById("pyrouter-current-backend");
    if (userNode) userNode.textContent = cfg.username;
    if (backendNode) backendNode.textContent = current;

    const select = document.getElementById("pyrouter-backend-select");
    if (select) {{
      select.addEventListener("change", (event) => setBackend(event.target.value));
    }}
    const routeBtn = document.getElementById("pyrouter-route-btn");
    if (routeBtn) {{
      routeBtn.addEventListener("click", () => {{
        const target = getBackend() === "def" ? "/X-My-Backend/def/home" : "/";
        routeViaTracker(target);
      }});
    }}
  }}

  function sameOriginWsURL(url) {{
    try {{
      const parsed = new URL(url, window.location.href);
      const locHost = window.location.host;
      if (parsed.protocol === "ws:" || parsed.protocol === "wss:") {{
        return parsed.host === locHost;
      }}
      if (parsed.protocol === "http:" || parsed.protocol === "https:") {{
        return parsed.host === locHost;
      }}
      return false;
    }} catch (_err) {{
      return false;
    }}
  }}

  function rewriteWs(url, backend) {{
    try {{
      const parsed = new URL(url, window.location.href);
      if (!sameOriginWsURL(parsed.toString())) return url;

      if (parsed.protocol === "http:" || parsed.protocol === "https:") {{
        parsed.protocol = parsed.protocol === "https:" ? "wss:" : "ws:";
      }}

      if (parsed.pathname.startsWith("/X-My-Backend/")) {{
        return parsed.toString();
      }}

      const path = parsed.pathname.startsWith("/") ? parsed.pathname : `/${{parsed.pathname}}`;
      parsed.pathname = `/X-My-Backend/${{backend}}${{path}}`;
      return parsed.toString();
    }} catch (_err) {{
      return url;
    }}
  }}

  function rewriteIframeURL(url, backend) {{
    try {{
      const parsed = new URL(url, window.location.href);
      if (parsed.origin !== window.location.origin) return url;
      if (backend === "def") return parsed.toString();

      let path = parsed.pathname.startsWith("/") ? parsed.pathname : `/${{parsed.pathname}}`;
      const prefix = "/X-My-Backend/";
      if (path.startsWith(prefix)) {{
        const tail = path.slice(prefix.length);
        const slashIdx = tail.indexOf("/");
        path = slashIdx === -1 ? "/" : tail.slice(slashIdx);
      }}

      parsed.pathname = `/X-My-Backend/${{backend}}${{path}}`;
      return parsed.toString();
    }} catch (_err) {{
      return url;
    }}
  }}

  function rewriteExistingIframes() {{
    const backend = getBackend();
    const frames = document.querySelectorAll("iframe[src]");
    for (const frame of frames) {{
      try {{
        const original = frame.getAttribute("src");
        if (!original) continue;
        const rewritten = rewriteIframeURL(original, backend);
        if (rewritten !== original) {{
          frame.setAttribute("src", rewritten);
        }}
      }} catch (_err) {{}}
    }}
  }}

  function patchIframes() {{
    const iframeProto = window.HTMLIFrameElement && window.HTMLIFrameElement.prototype;
    if (!iframeProto) return;

    const nativeSetAttribute = Element.prototype.setAttribute;
    Element.prototype.setAttribute = function(name, value) {{
      if (this instanceof HTMLIFrameElement && String(name).toLowerCase() === "src" && value != null) {{
        const rewritten = rewriteIframeURL(String(value), getBackend());
        return nativeSetAttribute.call(this, name, rewritten);
      }}
      return nativeSetAttribute.call(this, name, value);
    }};

    const srcDesc = Object.getOwnPropertyDescriptor(iframeProto, "src");
    if (srcDesc && srcDesc.set && srcDesc.get) {{
      Object.defineProperty(iframeProto, "src", {{
        configurable: true,
        enumerable: srcDesc.enumerable ?? true,
        get: function() {{
          return srcDesc.get.call(this);
        }},
        set: function(value) {{
          const rewritten = rewriteIframeURL(String(value), getBackend());
          return srcDesc.set.call(this, rewritten);
        }},
      }});
    }}

    const observer = new MutationObserver(() => rewriteExistingIframes());
    observer.observe(document.documentElement || document.body, {{
      subtree: true,
      childList: true,
      attributes: true,
      attributeFilter: ["src"],
    }});
  }}

  function patchFetch() {{
    const originalFetch = window.fetch;
    window.fetch = function(input, init) {{
      const nextInit = init ? Object.assign({{}}, init) : {{}};
      const headers = new Headers(nextInit.headers || (input instanceof Request ? input.headers : undefined));
      headers.set("X-My-Backend", getBackend());
      nextInit.headers = headers;
      return originalFetch.call(this, input, nextInit);
    }};
  }}

  function patchXHR() {{
    const open = XMLHttpRequest.prototype.open;
    const send = XMLHttpRequest.prototype.send;
    XMLHttpRequest.prototype.open = function() {{
      this.__pyrouterNeedsHeader = true;
      return open.apply(this, arguments);
    }};
    XMLHttpRequest.prototype.send = function() {{
      if (this.__pyrouterNeedsHeader) {{
        try {{ this.setRequestHeader("X-My-Backend", getBackend()); }} catch (_err) {{}}
      }}
      return send.apply(this, arguments);
    }};
  }}

  function patchWebSocket() {{
    const NativeWebSocket = window.WebSocket;
    function WrappedWebSocket(url, protocols) {{
      const rewritten = rewriteWs(url, getBackend());
      if (protocols !== undefined) return new NativeWebSocket(rewritten, protocols);
      return new NativeWebSocket(rewritten);
    }}
    WrappedWebSocket.prototype = NativeWebSocket.prototype;
    Object.defineProperty(WrappedWebSocket, "CONNECTING", {{ value: NativeWebSocket.CONNECTING }});
    Object.defineProperty(WrappedWebSocket, "OPEN", {{ value: NativeWebSocket.OPEN }});
    Object.defineProperty(WrappedWebSocket, "CLOSING", {{ value: NativeWebSocket.CLOSING }});
    Object.defineProperty(WrappedWebSocket, "CLOSED", {{ value: NativeWebSocket.CLOSED }});
    window.WebSocket = WrappedWebSocket;
  }}

  function trackerURL() {{
    const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
    return `${{proto}}//${{window.location.host}}${{cfg.tracking_endpoint}}`;
  }}

  function sendTrackerUpdate() {{
    const ws = state.trackerWs;
    if (!ws || ws.readyState !== ws.OPEN) return;
    ws.send(trackerPayload());
  }}

  function routeViaTracker(targetPath) {{
    const finalize = () => window.location.assign(targetPath);
    const fallback = window.setTimeout(finalize, 1200);

    let ws = state.trackerWs;
    const hasLiveWs = ws && (ws.readyState === ws.OPEN || ws.readyState === ws.CONNECTING);
    if (!hasLiveWs) {{
      ws = new window.WebSocket(trackerURL());
    }}
    if (!ws) {{
      finalize();
      return;
    }}

    ws.addEventListener("close", () => {{
      window.clearTimeout(fallback);
      finalize();
    }}, {{ once: true }});

    const sendAndClose = () => {{
      try {{
        if (ws.readyState === ws.OPEN) {{
          ws.send(trackerPayload());
        }}
      }} catch (_err) {{}}
      try {{ ws.close(); }} catch (_err) {{}}
    }};

    if (ws.readyState === ws.OPEN) {{
      sendAndClose();
    }} else {{
      ws.addEventListener("open", sendAndClose, {{ once: true }});
    }}
  }}

  function openTracker() {{
    if (state.trackerWs && (state.trackerWs.readyState === state.trackerWs.OPEN || state.trackerWs.readyState === state.trackerWs.CONNECTING)) {{
      return;
    }}

    const ws = new window.WebSocket(trackerURL());
    state.trackerWs = ws;

    ws.addEventListener("open", () => sendTrackerUpdate());
    ws.addEventListener("close", () => {{
      if (state.trackerTimer) window.clearTimeout(state.trackerTimer);
      state.trackerTimer = window.setTimeout(openTracker, 2000);
    }});
    ws.addEventListener("error", () => {{
      try {{ ws.close(); }} catch (_err) {{}}
    }});
  }}

  function init() {{
    patchFetch();
    patchXHR();
    patchWebSocket();
    patchIframes();
    ensureOverlay();
    rewriteExistingIframes();
    if (isTopWindow) {{
      openTracker();
      window.addEventListener("beforeunload", () => {{
        try {{ if (state.trackerWs) state.trackerWs.close(); }} catch (_err) {{}}
      }});
    }}
  }}

  if (document.readyState === "loading") {{
    document.addEventListener("DOMContentLoaded", init);
  }} else {{
    init();
  }}
}})();
</script>
"""


def inject_html(html: str, snippet: str) -> str:
    lower = html.lower()
    idx = lower.rfind("</body>")
    if idx == -1:
        return html + snippet
    return html[:idx] + snippet + html[idx:]
