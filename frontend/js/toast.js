import { icons } from "./icons.js";

const supportsPopover = Object.hasOwn(HTMLElement.prototype, "popover");
let toastSeq = 0;

function announce(text) {
  if (typeof document.ariaNotify === "function") {
    try {
      document.ariaNotify(text);
      return;
    } catch {}
  }
  const live = document.getElementById("toast-live");
  if (live) {
    live.textContent = "";
    requestAnimationFrame(() => {
      live.textContent = text;
    });
  }
}

function syncRegionVisibility(region) {
  const hasToasts = region.children.length > 0;
  if (supportsPopover) {
    const isOpen = region.matches(":popover-open");
    if (hasToasts && !isOpen) region.showPopover();
    else if (!hasToasts && isOpen) region.hidePopover();
  } else {
    region.classList.toggle(":popover-open", hasToasts);
  }
}

export function showToast(message, type = "info", durationMs = 3400) {
  // Suppress visual toasts while a modal dialog is open (per accessibility guidance)
  if (document.querySelector("dialog[open]")) {
    announce(message);
    return;
  }
  const region = document.getElementById("toast-region");
  if (!region) return;

  const id = `toast-${++toastSeq}`;
  const el = document.createElement("div");
  el.id = id;
  el.className = `toast toast-${type}`;

  const icoSpan = document.createElement("span");
  icoSpan.className = "toast-ico-wrap";
  const icoMarkup = type === "success" ? icons.check : type === "error" ? icons.alert : icons.info;
  icoSpan.innerHTML = icoMarkup.replace("<svg ", `<svg class="toast-ico" `);

  const msgSpan = document.createElement("span");
  msgSpan.className = "toast-msg";
  msgSpan.textContent = message;

  const closeBtn = document.createElement("button");
  closeBtn.type = "button";
  closeBtn.className = "toast-close";
  closeBtn.setAttribute("aria-label", "关闭通知");
  closeBtn.innerHTML = icons.x;

  let timer = null;
  let closing = false;
  const dismiss = () => {
    if (closing) return;
    closing = true;
    if (timer) {
      clearTimeout(timer);
      timer = null;
    }
    el.classList.add("is-leaving");
    setTimeout(() => {
      el.remove();
      syncRegionVisibility(region);
    }, 190);
  };

  closeBtn.addEventListener("click", dismiss);

  // Pause auto-dismiss when focused or hovered
  const pauseTimer = () => {
    if (timer) {
      clearTimeout(timer);
      timer = null;
    }
  };
  const scheduleDismiss = () => {
    if (durationMs > 0 && !timer && !closing) {
      timer = setTimeout(() => {
        if (!el.contains(document.activeElement)) dismiss();
      }, durationMs);
    }
  };
  el.addEventListener("pointerenter", pauseTimer);
  el.addEventListener("pointerleave", scheduleDismiss);
  el.addEventListener("focusin", pauseTimer);
  el.addEventListener("focusout", scheduleDismiss);

  el.append(icoSpan, msgSpan, closeBtn);
  region.appendChild(el);
  syncRegionVisibility(region);

  announce(message);
  scheduleDismiss();
}
