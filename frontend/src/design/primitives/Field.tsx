import { CaretDown, WarningCircle } from "@phosphor-icons/react";
import {
  forwardRef,
  useId,
  type InputHTMLAttributes,
  type ReactNode,
  type SelectHTMLAttributes,
  type TextareaHTMLAttributes,
} from "react";
import { cx } from "../../lib/cx";

export interface FieldShellProps {
  /** Always rendered above the control. Never use a placeholder as the label. */
  label: string;
  /** Helper text under the label, before the control. */
  description?: string;
  /** Error message. Presence marks the control invalid. */
  error?: string;
  required?: boolean;
  className?: string;
  /** Receives the ids the control must reference. */
  children: (ids: {
    id: string;
    describedBy: string | undefined;
    invalid: boolean;
  }) => ReactNode;
}

/** Label / description / error scaffolding shared by every form control. */
export function Field({
  label,
  description,
  error,
  required = false,
  className,
  children,
}: FieldShellProps) {
  const id = useId();
  const descId = `${id}-desc`;
  const errId = `${id}-err`;
  const describedBy =
    [description ? descId : null, error ? errId : null]
      .filter(Boolean)
      .join(" ") || undefined;

  return (
    <div className={cx("field", className)}>
      <label className="field__label t-label" htmlFor={id}>
        {label}
        {required ? (
          <span className="field__required" aria-hidden="true">
            *
          </span>
        ) : null}
      </label>
      {description ? (
        <p className="field__desc t-caption" id={descId}>
          {description}
        </p>
      ) : null}
      {children({ id, describedBy, invalid: Boolean(error) })}
      {error ? (
        <p className="field__error t-caption" id={errId} role="alert">
          <WarningCircle size={14} aria-hidden="true" />
          {error}
        </p>
      ) : null}
    </div>
  );
}

type ControlProps = Pick<
  FieldShellProps,
  "label" | "description" | "error" | "required"
> & { className?: string };

export interface TextFieldProps
  extends
    Omit<
      InputHTMLAttributes<HTMLInputElement>,
      "id" | "required" | "className"
    >,
    ControlProps {}

export const TextField = forwardRef<HTMLInputElement, TextFieldProps>(
  function TextField(
    { label, description, error, required, className, ...rest },
    ref,
  ) {
    return (
      <Field
        label={label}
        description={description}
        error={error}
        required={required}
        className={className}
      >
        {({ id, describedBy, invalid }) => (
          <input
            {...rest}
            ref={ref}
            id={id}
            required={required}
            aria-describedby={describedBy}
            aria-invalid={invalid || undefined}
            className={cx("input", invalid && "input--invalid")}
          />
        )}
      </Field>
    );
  },
);

export interface TextAreaProps
  extends
    Omit<
      TextareaHTMLAttributes<HTMLTextAreaElement>,
      "id" | "required" | "className"
    >,
    ControlProps {}

export const TextArea = forwardRef<HTMLTextAreaElement, TextAreaProps>(
  function TextArea(
    { label, description, error, required, className, rows = 4, ...rest },
    ref,
  ) {
    return (
      <Field
        label={label}
        description={description}
        error={error}
        required={required}
        className={className}
      >
        {({ id, describedBy, invalid }) => (
          <textarea
            {...rest}
            ref={ref}
            id={id}
            rows={rows}
            required={required}
            aria-describedby={describedBy}
            aria-invalid={invalid || undefined}
            className={cx("input", invalid && "input--invalid")}
          />
        )}
      </Field>
    );
  },
);

export interface SelectOption {
  value: string;
  label: string;
  disabled?: boolean;
}

export interface SelectProps
  extends
    Omit<
      SelectHTMLAttributes<HTMLSelectElement>,
      "id" | "required" | "className" | "children"
    >,
    ControlProps {
  options: SelectOption[];
}

export const Select = forwardRef<HTMLSelectElement, SelectProps>(
  function Select(
    { label, description, error, required, className, options, ...rest },
    ref,
  ) {
    return (
      <Field
        label={label}
        description={description}
        error={error}
        required={required}
        className={className}
      >
        {({ id, describedBy, invalid }) => (
          <span className="field__select">
            <select
              {...rest}
              ref={ref}
              id={id}
              required={required}
              aria-describedby={describedBy}
              aria-invalid={invalid || undefined}
              className={cx("input", invalid && "input--invalid")}
            >
              {options.map((opt) => (
                <option
                  key={opt.value}
                  value={opt.value}
                  disabled={opt.disabled}
                >
                  {opt.label}
                </option>
              ))}
            </select>
            <CaretDown
              size={14}
              className="field__select-chevron"
              aria-hidden="true"
            />
          </span>
        )}
      </Field>
    );
  },
);

export default Field;
