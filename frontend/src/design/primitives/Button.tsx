import { forwardRef, type ButtonHTMLAttributes, type ReactNode } from "react";
import { cx } from "../../lib/cx";
import { Spinner } from "./Spinner";

export type ButtonVariant = "primary" | "secondary" | "ghost" | "danger";
export type ButtonSize = "sm" | "md" | "lg";

export interface ButtonProps extends Omit<
  ButtonHTMLAttributes<HTMLButtonElement>,
  "children"
> {
  variant?: ButtonVariant;
  size?: ButtonSize;
  /** Shows a spinner and blocks activation. */
  loading?: boolean;
  /** Leading icon. Use a Phosphor icon at 16/18/20. */
  icon?: ReactNode;
  /** Trailing icon. */
  iconRight?: ReactNode;
  /** Stretch to the container width. */
  block?: boolean;
  children?: ReactNode;
}

const SPINNER_SIZE: Record<ButtonSize, number> = { sm: 13, md: 15, lg: 17 };

export const Button = forwardRef<HTMLButtonElement, ButtonProps>(
  function Button(
    {
      variant = "secondary",
      size = "md",
      loading = false,
      icon,
      iconRight,
      block = false,
      disabled,
      className,
      children,
      type = "button",
      ...rest
    },
    ref,
  ) {
    const isDisabled = disabled || loading;
    return (
      <button
        {...rest}
        ref={ref}
        type={type}
        disabled={isDisabled}
        aria-busy={loading || undefined}
        className={cx(
          "btn",
          `btn--${variant}`,
          `btn--${size}`,
          block && "btn--block",
          loading && "btn--loading",
          className,
        )}
      >
        <span className="btn__body">
          {icon ? (
            <span className="btn__icon" aria-hidden="true">
              {icon}
            </span>
          ) : null}
          {children}
          {iconRight ? (
            <span className="btn__icon" aria-hidden="true">
              {iconRight}
            </span>
          ) : null}
        </span>
        {loading ? (
          <span className="btn__spinner">
            <Spinner size={SPINNER_SIZE[size]} />
          </span>
        ) : null}
      </button>
    );
  },
);

export default Button;
