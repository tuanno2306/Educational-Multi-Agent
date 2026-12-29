const counts = new WeakMap<File, Promise<number | null>>();

/** Số trang của tệp PDF; null khi trình duyệt không đọc được (máy chủ vẫn kiểm tra lại khi chấm). */
export function countPdfPages(file: File): Promise<number | null> {
  let count = counts.get(file);
  if (!count) {
    count = Promise.all([import("pdf-lib"), file.arrayBuffer()])
      .then(([{ PDFDocument }, bytes]) => PDFDocument.load(bytes, { ignoreEncryption: true, updateMetadata: false }))
      .then((pdf) => pdf.getPageCount())
      .catch(() => null);
    counts.set(file, count);
  }
  return count;
}

export type PageRange = { start: string; end: string };

/** Giới hạn mỗi lần đọc, khớp với máy chủ. */
export const MAX_PAGES = 20;

/** Những trang sẽ được đọc; `blocker` là lý do chưa thể chấm với khoảng trang này. */
export function readPages(pages: number, range: PageRange) {
  const first = range.start ? Number(range.start) : 1;
  const last = range.end ? Number(range.end) : pages;
  const valid = Number.isInteger(first) && Number.isInteger(last) && first >= 1 && last <= pages && first <= last;
  const reading = valid ? last - first + 1 : 0;
  const blocker = !valid ? `Khoảng trang chưa đúng, tệp có ${pages} trang`
    : reading > MAX_PAGES ? `Tệp có ${pages} trang, mỗi lần đọc tối đa ${MAX_PAGES}` : "";
  return { first, last, valid, reading, blocker };
}
