/**
 * The grouped-list scaffolding the whole Settings page is built from: a
 * sectioned card, and rows with the label on the left, the control on the
 * right, and an explanation underneath when one is needed.
 */
import type { ReactNode } from "react";
import { cx } from "../../lib/cx";

export interface SettingsSectionProps {
  title: string;
  /** One sentence under the section title. */
  description?: string;
  /** Right-hand header slot: a badge, a button. */
  action?: ReactNode;
  id?: string;
  children: ReactNode;
}

export function SettingsSection({
  title,
  description,
  action,
  id,
  children,
}: SettingsSectionProps) {
  return (
    <section className="set-section" id={id}>
      <div className="set-section__head">
        <div>
          <h2 className="t-title-3">{title}</h2>
          {description ? (
            <p className="t-caption set-muted">{description}</p>
          ) : null}
        </div>
        {action ? <div className="set-section__action">{action}</div> : null}
      </div>
      <div className="set-rows">{children}</div>
    </section>
  );
}

export interface SettingsRowProps {
  label: string;
  description?: string;
  /** The control, right-aligned on wide screens. */
  control?: ReactNode;
  /** Full-width content below the label, for anything a row cannot hold. */
  children?: ReactNode;
  /** Stack the control under the label instead of beside it. */
  stack?: boolean;
  /** Dim the row and explain why it cannot be used. */
  disabledReason?: string;
}

export function SettingsRow({
  label,
  description,
  control,
  children,
  stack = false,
  disabledReason,
}: SettingsRowProps) {
  return (
    <div className={cx("set-row", stack && "set-row--stack", disabledReason && "set-row--off")}>
      <div className="set-row__main">
        <div className="set-row__text">
          <span className="t-label">{label}</span>
          {description ? (
            <span className="t-caption set-muted">{description}</span>
          ) : null}
          {disabledReason ? (
            <span className="t-caption set-warn">{disabledReason}</span>
          ) : null}
        </div>
        {control ? <div className="set-row__control">{control}</div> : null}
      </div>
      {children ? <div className="set-row__body">{children}</div> : null}
    </div>
  );
}
