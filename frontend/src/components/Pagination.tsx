import { PAGE_SIZES, type PageSize } from "../runsQuery";

export function Pagination({
  page,
  last,
  size,
  total,
  onPage,
  onSize,
}: {
  page: number;
  last: number;
  size: PageSize;
  total: number;
  onPage: (page: number) => void;
  onSize: (size: PageSize) => void;
}) {
  const first = total === 0 ? 0 : (page - 1) * size + 1;
  const end = Math.min(page * size, total);
  const button =
    "label border border-line-strong bg-surface px-3 py-1.5 text-ink transition-colors hover:border-accent hover:text-accent disabled:cursor-not-allowed disabled:opacity-40 disabled:hover:border-line-strong disabled:hover:text-ink";
  return (
    <nav aria-label="Pagination" className="flex flex-wrap items-center justify-between gap-x-6 gap-y-3 pt-4">
      <p className="text-sm text-muted">
        {total === 0 ? "No runs" : <>Showing <span className="mono text-ink">{first}–{end}</span> of <span className="mono text-ink">{total}</span></>}
      </p>
      <div className="flex flex-wrap items-center gap-3">
        <label className="flex items-center gap-2 text-sm text-muted">
          Rows per page
          <select
            value={size}
            onChange={(event) => onSize(Number(event.target.value) as PageSize)}
            className="border border-line-strong bg-surface px-2 py-1 text-ink"
          >
            {PAGE_SIZES.map((n) => (
              <option key={n} value={n}>
                {n}
              </option>
            ))}
          </select>
        </label>
        <button type="button" className={button} disabled={page <= 1} onClick={() => onPage(page - 1)}>
          Previous
        </button>
        <span className="mono text-sm" aria-live="polite">
          Page {page} of {last}
        </span>
        <button type="button" className={button} disabled={page >= last} onClick={() => onPage(page + 1)}>
          Next
        </button>
      </div>
    </nav>
  );
}
