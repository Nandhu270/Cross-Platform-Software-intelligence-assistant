export function FormField({
  id,
  label,
  type = 'text',
  value,
  onChange,
  error,
  placeholder,
  autoComplete,
  required = false,
  multiline = false,
  rows = 3,
}) {
  const inputClasses = `w-full rounded-lg border bg-slate-950/70 px-3.5 py-2.5 text-sm text-slate-100 placeholder-slate-500 focus:outline-none focus:ring-2 ${
    error
      ? 'border-rose-500/70 focus:ring-rose-500/40'
      : 'border-slate-700 focus:border-indigo-500 focus:ring-indigo-500/40'
  }`;

  return (
    <div>
      <label
        htmlFor={id}
        className="mb-1.5 block text-sm font-medium text-slate-200"
      >
        {label}
        {required && <span className="ml-1 text-rose-400">*</span>}
      </label>
      {multiline ? (
        <textarea
          id={id}
          name={id}
          rows={rows}
          value={value}
          onChange={onChange}
          placeholder={placeholder}
          required={required}
          aria-invalid={Boolean(error)}
          className={inputClasses}
        />
      ) : (
        <input
          id={id}
          name={id}
          type={type}
          value={value}
          onChange={onChange}
          placeholder={placeholder}
          autoComplete={autoComplete}
          required={required}
          aria-invalid={Boolean(error)}
          className={inputClasses}
        />
      )}
      {error && (
        <p className="mt-1.5 text-xs text-rose-400" role="status">
          {error}
        </p>
      )}
    </div>
  );
}
