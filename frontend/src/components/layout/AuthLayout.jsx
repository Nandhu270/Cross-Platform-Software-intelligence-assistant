import { appConfig } from '../../config/env';

export function AuthLayout({ title, subtitle, children }) {
  return (
    <main className="min-h-screen bg-slate-950 text-slate-100 flex items-center justify-center px-4 py-10">
      <div className="w-full max-w-md rounded-2xl border border-slate-800 bg-slate-900/80 p-8 shadow-2xl">
        <div className="mb-6">
          <p className="text-xs font-semibold uppercase tracking-wider text-indigo-400">
            {appConfig.appName}
          </p>
          <h1 className="mt-2 text-2xl font-semibold text-white">{title}</h1>
          {subtitle && (
            <p className="mt-1.5 text-sm text-slate-400">{subtitle}</p>
          )}
        </div>
        {children}
      </div>
    </main>
  );
}
