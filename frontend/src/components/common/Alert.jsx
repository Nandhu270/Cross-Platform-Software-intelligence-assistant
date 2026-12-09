const VARIANT_CLASSES = {
  error: 'border-rose-500/40 bg-rose-950/50 text-rose-200',
  success: 'border-emerald-500/40 bg-emerald-950/50 text-emerald-200',
  info: 'border-indigo-500/40 bg-indigo-950/50 text-indigo-200',
};

export function Alert({ variant = 'info', children }) {
  if (!children) {
    return null;
  }

  return (
    <div
      role="alert"
      className={`rounded-lg border px-4 py-3 text-sm ${VARIANT_CLASSES[variant] || VARIANT_CLASSES.info}`}
    >
      {children}
    </div>
  );
}
