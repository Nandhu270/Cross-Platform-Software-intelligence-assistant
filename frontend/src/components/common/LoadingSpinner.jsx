export function LoadingSpinner({ label = 'Loading...' }) {
  return (
    <div
      className="flex items-center justify-center gap-3 py-10 text-sm text-slate-300"
      role="status"
      aria-live="polite"
    >
      <span className="h-5 w-5 animate-spin rounded-full border-2 border-indigo-400 border-t-transparent" />
      <span>{label}</span>
    </div>
  );
}
