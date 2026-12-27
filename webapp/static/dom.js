// Element helpers. Text always goes in as text: invoice content is untrusted.
export function h(tag, attrs = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === undefined || v === null || v === false) continue;
    if (k === "text") el.textContent = v;
    else if (k === "class") el.className = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k in el && !k.includes("-") && k !== "width" && k !== "height") el[k] = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  el.append(...kids.flat().filter((k) => k !== null && k !== undefined && k !== false));
  return el;
}

export function svg(tag, attrs) {
  const el = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v);
  return el;
}

export class ApiError extends Error {}

/** JSON in, JSON out. A failure always carries a sentence the visitor can act on. */
export async function api(path, body, wait) {
  const form = body instanceof FormData;
  let res;
  try {
    res = await fetch(path, body === undefined ? {} : {
      ...(wait ? { signal: AbortSignal.timeout(wait) } : {}),
      method: "POST",
      headers: form ? {} : { "Content-Type": "application/json" },
      body: form ? body : JSON.stringify(body),
    });
  } catch {
    throw new ApiError("The server did not answer. Check your connection and try again.");
  }
  let data = null;
  try { data = await res.json(); } catch { /* handled below */ }
  if (!res.ok) {
    const said = typeof data?.error === "string" ? data.error : "";
    const err = new ApiError(said || `The server returned an error (${res.status}). Try again in a minute.`);
    err.status = res.status;
    throw err;
  }
  if (data === null) throw new ApiError("The server sent a reply this page cannot read. Try again in a minute.");
  return data;
}
