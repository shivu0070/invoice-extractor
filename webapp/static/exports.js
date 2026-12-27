// What leaves the page: CSV and JSON, in the shapes the API contract names.

const NUMBER = /^[-+(]?\s*[^\p{L}\d\s=@|]{0,3}\s*[-+]?\d[\d.,'’\s]*\s*[^\p{L}\d\s=@|(]{0,3}\)?$/u;
const RISKY = /^[\s\u0000-\u001f]*[=+\-@＝＋－＠]/u;

/** A leading = + - @ can run as a formula in a spreadsheet. Plain figures such as -5,00 stay as they are. */
export function safeCell(text) {
  const s = String(text ?? "");
  if (!RISKY.test(s) && !/^[\t\r\n]/.test(s)) return s;
  if (NUMBER.test(s) || /^-+$/.test(s)) return s;
  return "'" + s;
}

const quote = (s) => (/[",;\r\n\t]/.test(s) || s !== s.trim() ? `"${s.replaceAll('"', '""')}"` : s);

/** Headings may repeat or be blank; a JSON object needs each one once. */
export function uniqueColumns(columns, taken = []) {
  const used = new Set(taken);
  return columns.map((c, i) => {
    const base = c.trim() || `Column ${i + 1}`;
    let name = base;
    for (let n = 2; used.has(name); n++) name = `${base} (${n})`;
    used.add(name);
    return name;
  });
}

export function toCSV(doc) {
  const names = [];
  const own = ["page", "invoice_number", "invoice_date"];
  const pages = doc.pages.map((p) => ({ p, cols: uniqueColumns(p.columns, own) }));
  for (const { cols } of pages) for (const c of cols) if (!names.includes(c)) names.push(c);
  const out = [[...own, ...names]];
  for (const { p, cols } of pages) {
    for (const row of p.rows) {
      const at = new Map(cols.map((c, i) => [c, row.values[i]]));
      out.push([String(p.number), p.fields.invoice_number, p.fields.invoice_date,
        ...names.map((n) => at.get(n) ?? "")]);
    }
  }
  return "\ufeff" + out.map((r) => r.map((c) => quote(safeCell(c))).join(",")).join("\r\n") + "\r\n";
}

/** `verdict(page)` gives {checked, needs_review, reasons}. `columns` keeps the printed order, which a
    JSON object does not promise. */
export function toPayload(doc, verdict) {
  return {
    filename: doc.filename,
    pages: doc.pages.map((p) => {
      const cols = uniqueColumns(p.columns);
      return {
        number: p.number,
        fields: { ...p.fields },
        columns: cols,
        line_items: p.rows.map((r) => Object.fromEntries(cols.map((c, i) => [c, r.values[i]]))),
        ...verdict(p),
      };
    }),
  };
}

export function download(name, type, text) {
  const url = URL.createObjectURL(new Blob([text], { type }));
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 10000);
}
