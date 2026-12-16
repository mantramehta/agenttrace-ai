import { type ReactNode, useId } from "react";

/**
 * An instrument pane: hairline border, crop-mark ticks, and a ruled header strip with an optional
 * index tag ("01") and right-aligned metadata. Replaces the generic rounded card.
 */
export function Panel({
  title,
  index,
  meta,
  children,
  className = "",
  id,
}: {
  title: string;
  index?: string;
  meta?: ReactNode;
  children: ReactNode;
  className?: string;
  /** An anchor for in-page links. */
  id?: string;
}) {
  const headingId = useId();
  return (
    <section id={id} aria-labelledby={headingId} className={`panel ${className}`}>
      <div className="panel-head">
        <h2 id={headingId} className="label flex items-center gap-2">
          {index ? (
            <span aria-hidden="true" className="text-accent">
              {index}
            </span>
          ) : null}
          {title}
        </h2>
        {meta ? <span className="label normal-case tracking-normal">{meta}</span> : null}
      </div>
      <div className="panel-body">{children}</div>
    </section>
  );
}
