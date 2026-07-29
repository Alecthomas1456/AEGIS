import type { ReactNode } from "react";
import { cx } from "../../lib/cx";

export interface EmptyProps {
  /** A Phosphor icon at size 22. */
  icon?: ReactNode;
  title: string;
  /** One plain sentence explaining why this is empty or what to do next. */
  description?: string;
  /** A single primary action, usually a Button. */
  action?: ReactNode;
  className?: string;
}

/** Empty state for lists, feeds and panels with nothing to show yet. */
export function Empty({
  icon,
  title,
  description,
  action,
  className,
}: EmptyProps) {
  return (
    <div className={cx("empty", className)}>
      {icon ? (
        <span className="empty__icon" aria-hidden="true">
          {icon}
        </span>
      ) : null}
      <p className="empty__title t-title-3">{title}</p>
      {description ? <p className="empty__body t-body">{description}</p> : null}
      {action ? <div>{action}</div> : null}
    </div>
  );
}

export default Empty;
