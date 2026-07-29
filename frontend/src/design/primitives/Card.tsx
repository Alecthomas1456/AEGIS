import { forwardRef, type HTMLAttributes, type ReactNode } from "react";
import { cx } from "../../lib/cx";

export type CardPadding = "none" | "sm" | "md" | "lg";

export interface CardProps extends Omit<
  HTMLAttributes<HTMLDivElement>,
  "title"
> {
  padding?: CardPadding;
  /** Adds hover/press affordance. Pair with `onClick` or wrap a link. */
  interactive?: boolean;
  /** Header title. Rendered at title-2. */
  title?: ReactNode;
  /** Optional right-hand header slot: a button, badge or menu. */
  action?: ReactNode;
  children?: ReactNode;
}

/** Flat white surface card. Use `Glass` instead when floating over imagery. */
export const Card = forwardRef<HTMLDivElement, CardProps>(function Card(
  {
    padding = "md",
    interactive = false,
    title,
    action,
    className,
    children,
    ...rest
  },
  ref,
) {
  return (
    <div
      {...rest}
      ref={ref}
      className={cx(
        "card",
        `card--${padding}`,
        interactive && "card--interactive",
        className,
      )}
    >
      {title || action ? (
        <div className="card__header">
          {title ? (
            <h2 className="card__title t-title-2">{title}</h2>
          ) : (
            <span />
          )}
          {action ? <div className="card__action">{action}</div> : null}
        </div>
      ) : null}
      {children}
    </div>
  );
});

export default Card;
