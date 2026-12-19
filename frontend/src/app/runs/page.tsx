"use client";

import { Activity, Loader2, LogIn, RefreshCw } from "lucide-react";
import Link from "next/link";
import { useEffect, useState } from "react";

import { ExecutionRunRecord, getStoredToken, listExecutionRuns } from "@/lib/api";

function getRunStatusBadgeClass(status: string): string {
  switch (status) {
    case "completed":
      return "border-emerald-500/30 bg-emerald-500/15 text-emerald-300";
    case "failed":
      return "border-rose-500/30 bg-rose-500/15 text-rose-300";
    case "waiting_for_approval":
      return "border-fuchsia-500/30 bg-fuchsia-500/15 text-fuchsia-300";
    case "running":
      return "border-sky-500/30 bg-sky-500/15 text-sky-300";
    default:
      return "border-slate-700 bg-slate-800 text-slate-300";
  }
}

export default function RunsPage() {
  const [authChecked, setAuthChecked] = useState(false);
  const [isAuthenticated, setIsAuthenticated] = useState(false);
  const [runs, setRuns] = useState<ExecutionRunRecord[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    const authed = Boolean(getStoredToken());
    setIsAuthenticated(authed);
    setAuthChecked(true);
  }, []);

  async function loadRuns() {
    setLoading(true);
    setError(null);
    try {
      const data = await listExecutionRuns();
      setRuns(data);
    } catch {
      setError("Failed to load execution runs. Ensure the FastAPI backend (:8000) is running.");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    if (!authChecked || !isAuthenticated) return;
    void loadRuns();
  }, [authChecked, isAuthenticated]);

  if (!authChecked) {
    return (
      <div className="mx-auto flex w-full max-w-6xl items-center justify-center px-6 py-20 text-xs text-slate-400">
        <Loader2 className="mr-2 h-4 w-4 animate-spin text-sky-400" />
        Loading Execution Runs...
      </div>
    );
  }

  if (!isAuthenticated) {
    return (
      <div className="mx-auto w-full max-w-6xl px-6 py-16">
        <div className="mx-auto max-w-md rounded-2xl border border-slate-800 bg-slate-900/70 p-8 text-center">
          <div className="mx-auto mb-4 flex h-12 w-12 items-center justify-center rounded-xl border border-sky-500/30 bg-sky-500/10">
            <Activity className="h-6 w-6 text-sky-400" />
          </div>
          <h1 className="text-lg font-bold text-white">Execution Runs & Cost Telemetry</h1>
          <p className="mt-2 text-xs leading-relaxed text-slate-400">
            Sign in to inspect workflow execution history, token usage, and estimated USD cost
            across your workspace.
          </p>
          <Link
            href="/auth"
            className="mt-6 inline-flex items-center gap-2 rounded-lg bg-sky-600 px-4 py-2 text-xs font-semibold text-white transition hover:bg-sky-500"
          >
            <LogIn className="h-4 w-4" />
            Sign In to Continue
          </Link>
        </div>
      </div>
    );
  }

  return (
    <div className="mx-auto w-full max-w-6xl space-y-6 p-8">
      <div className="flex items-center justify-between">
        <div className="flex items-center gap-2.5">
          <Activity className="h-5 w-5 text-sky-400" />
          <h1 className="text-xl font-bold text-white">Execution Runs & Cost Telemetry</h1>
        </div>
        <button
          type="button"
          disabled={loading}
          onClick={() => void loadRuns()}
          className="inline-flex items-center gap-1.5 rounded-md border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs font-medium text-slate-200 hover:bg-slate-800 disabled:opacity-50"
        >
          <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
          Refresh
        </button>
      </div>

      {error && (
        <div className="rounded-lg border border-amber-500/30 bg-amber-950/30 px-4 py-3 text-xs text-amber-300">
          {error}
        </div>
      )}

      <div className="overflow-hidden rounded-xl border border-slate-800 bg-slate-900/60">
        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="border-b border-slate-800 bg-slate-950/80 text-slate-400">
              <tr>
                <th className="px-4 py-3 font-medium">Run ID</th>
                <th className="px-4 py-3 font-medium">Status</th>
                <th className="px-4 py-3 font-medium">Tokens</th>
                <th className="px-4 py-3 font-medium">Est. Cost (USD)</th>
                <th className="px-4 py-3 font-medium">Created</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/70">
              {loading ? (
                <tr>
                  <td colSpan={5} className="px-4 py-8 text-center text-slate-500">
                    Loading execution runs...
                  </td>
                </tr>
              ) : runs.length === 0 ? (
                <tr>
                  <td colSpan={5} className="px-4 py-8 text-center text-slate-500">
                    No execution runs recorded yet.
                  </td>
                </tr>
              ) : (
                runs.map((run) => (
                  <tr key={run.id} className="hover:bg-slate-800/40">
                    <td className="px-4 py-3 font-mono text-slate-200">{run.id.slice(0, 8)}...</td>
                    <td className="px-4 py-3">
                      <span
                        className={`inline-flex rounded-full border px-2.5 py-0.5 font-medium ${getRunStatusBadgeClass(run.status)}`}
                      >
                        {run.status}
                      </span>
                    </td>
                    <td className="px-4 py-3 text-slate-300">{run.total_tokens}</td>
                    <td className="px-4 py-3 font-mono text-emerald-400">
                      ${Number(run.estimated_cost_usd).toFixed(6)}
                    </td>
                    <td className="px-4 py-3 text-slate-400">
                      {new Date(run.created_at).toLocaleString()}
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}
