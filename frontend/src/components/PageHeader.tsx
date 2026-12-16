import type { ReactNode } from "react";
import { Link } from "react-router";

export function PageHeader({
  title,
  eyebrow,
  description,
  crumbs = [],
}: {
  title: string;
  /** The section tag above the title ("01 / RUNS"); on a page with breadcrumbs it is the current page, last in the trail. */
  eyebrow?: string;
  description?: ReactNode;
  crumbs?: { label: string; to: string }[];
}) {
  return (
    <div className="mb-8 border-b border-line pb-6">
      {crumbs.length > 0 ? (
        <nav aria-label="Breadcrumb" className="label mb-3">
          <ol className="flex flex-wrap items-center gap-2">
            {crumbs.map((crumb) => (
              <li key={crumb.to} className="flex items-center gap-2">
                <Link to={crumb.to} className="underline-offset-4 transition-colors hover:text-accent hover:underline">
                  {crumb.label}
                </Link>
                <span aria-hidden="true">/</span>
              </li>
            ))}
            {eyebrow ? (
              <li aria-current="page" className="text-ink">
                {eyebrow}
              </li>
            ) : null}
          </ol>
        </nav>
      ) : null}
      {eyebrow && crumbs.length === 0 ? (
        <p aria-hidden="true" className="label mb-2 text-accent">
          {eyebrow}
        </p>
      ) : null}
      <h1 className="text-3xl font-semibold tracking-tight sm:text-4xl">{title}</h1>
      {description ? <p className="mt-3 max-w-3xl text-muted">{description}</p> : null}
    </div>
  );
}

/** A "what this screen will do" list for the placeholder pages. */
export function Planned({ items }: { items: string[] }) {
  return (
    <section aria-labelledby="planned-heading" className="border border-dashed border-line-strong p-4">
      <h2 id="planned-heading" className="label mb-3">
        Planned for this screen
      </h2>
      <ul className="space-y-2">
        {items.map((item) => (
          <li key={item} className="flex gap-3">
            <span aria-hidden="true" className="mt-2 size-2 shrink-0 border border-line-strong" />
            <span>{item}</span>
          </li>
        ))}
      </ul>
    </section>
  );
}
