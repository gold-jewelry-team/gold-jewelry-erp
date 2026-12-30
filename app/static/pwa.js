(function () {
  "use strict";

  const standalone = window.matchMedia("(display-mode: standalone)").matches
    || window.navigator.standalone === true;
  const ua = window.navigator.userAgent || "";
  const isIOS = /iPad|iPhone|iPod/.test(ua)
    || (window.navigator.platform === "MacIntel" && window.navigator.maxTouchPoints > 1);
  const installName = document.querySelector('link[rel="manifest"]')?.getAttribute("href")?.includes("/employee/quote/")
    ? "快速報價"
    : "黃金珠寶 ERP";
  const installVerb = installName === "快速報價" ? "安裝快速報價" : "安裝 ERP";

  if (!standalone) {
    const banner = document.createElement("aside");
    banner.className = "pwa-install-banner";
    banner.setAttribute("role", "region");
    banner.setAttribute("aria-label", installVerb);
    banner.setAttribute("aria-live", "polite");
    banner.hidden = true;

    const copy = document.createElement("div");
    copy.className = "pwa-install-copy";
    const title = document.createElement("strong");
    title.textContent = installName === "快速報價" ? "安裝快速報價到手機主畫面" : "安裝 ERP 到手機主畫面";
    const hint = document.createElement("span");
    hint.textContent = isIOS
      ? "使用 Safari 的分享功能，選擇「加入主畫面」。"
      : "加入主畫面後，下次可直接像 App 一樣開啟。";
    copy.append(title, hint);

    const button = document.createElement("button");
    button.type = "button";
    button.className = "pwa-install-button";
    button.textContent = installVerb;
    button.setAttribute("aria-label", installVerb+"到主畫面");

    const style = document.createElement("style");
    style.textContent = [
      ".pwa-install-banner{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;width:min(calc(100% - 24px),1120px);margin:12px auto 8px;padding:11px 13px;border:1px solid #d7bd7b;border-radius:14px;background:linear-gradient(105deg,#fffaf0,#f0f6ee);color:#3e443d;box-shadow:0 3px 12px #263b3012;font:13px/1.55 system-ui,-apple-system,'Noto Sans TC',sans-serif}",
      ".pwa-install-banner[hidden]{display:none!important}",
      ".pwa-install-copy{display:grid;gap:2px;min-width:0;flex:1 1 190px}",
      ".pwa-install-copy strong{color:#526b58;font-size:13px;font-weight:800}",
      ".pwa-install-copy span{color:#68756a;font-size:12px;overflow-wrap:anywhere}",
      ".pwa-install-button{flex:0 0 auto;min-height:44px;padding:9px 17px;border:1px solid #668c70;border-radius:11px;background:#668c70;color:#fff;font:750 14px system-ui,-apple-system,'Noto Sans TC',sans-serif;cursor:pointer;touch-action:manipulation}",
      ".pwa-install-button:focus-visible{outline:3px solid #d7bd7b;outline-offset:3px}",
      ".pwa-install-dialog{max-width:min(90vw,380px);border:1px solid #d9dfd5;border-radius:16px;padding:20px;color:#344238;background:#fff;box-shadow:0 12px 40px #18251b33;font:14px/1.7 system-ui,-apple-system,'Noto Sans TC',sans-serif}",
      ".pwa-install-dialog::backdrop{background:#18251b66}",
      ".pwa-install-dialog button{min-height:44px;margin-top:12px;padding:8px 16px;border:0;border-radius:10px;background:#668c70;color:#fff;font:700 14px system-ui,-apple-system,'Noto Sans TC',sans-serif}",
      "@media(max-width:420px){.pwa-install-banner{gap:8px;margin-top:8px;padding:10px}.pwa-install-copy{flex-basis:100%}.pwa-install-button{width:100%}}"
    ].join("");
    document.head.appendChild(style);

    /* Keep the install prompt in normal page flow, away from floating controls. */
    document.body.prepend(banner);
    banner.append(copy, button);

    let installPrompt = null;
    window.addEventListener("beforeinstallprompt", function (event) {
      event.preventDefault();
      installPrompt = event;
      banner.hidden = false;
    });

    if (isIOS) banner.hidden = false;

    button.addEventListener("click", async function () {
      if (installPrompt) {
        button.disabled = true;
        try {
          installPrompt.prompt();
          await installPrompt.userChoice;
        } finally {
          installPrompt = null;
          button.disabled = false;
          banner.hidden = true;
        }
        return;
      }
      if (isIOS) {
        const dialog = document.createElement("dialog");
        dialog.className = "pwa-install-dialog";
        const dialogTitle = document.createElement("strong");
        dialogTitle.textContent = "將"+installName+"加入主畫面";
        const message = document.createElement("p");
        message.textContent = "請使用 Safari 開啟本系統，點選「分享」圖示，再選擇「加入主畫面」。完成後就能直接開啟"+installName+"。";
        const close = document.createElement("button");
        close.type = "button";
        close.textContent = "知道了";
        close.addEventListener("click", function () { dialog.close(); dialog.remove(); });
        dialog.append(dialogTitle, message, close);
        document.body.appendChild(dialog);
        dialog.showModal();
      }
    });

    window.addEventListener("appinstalled", function () {
      banner.hidden = true;
    });
  }

  if ("serviceWorker" in navigator && window.location.protocol === "https:") {
    window.addEventListener("load", function () {
      navigator.serviceWorker.register("/service-worker.js", { scope: "/" }).catch(function () {
        /* PWA enhancements are optional; the ordinary web app remains usable. */
      });
    });
  }
})();
