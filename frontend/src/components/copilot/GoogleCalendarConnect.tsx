"use client";

import { CalendarCheck, CalendarPlus, Loader2, Save } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";

import { connectGoogleCalendar, getStoredToken } from "@/lib/api";
import {
  isCalendarTool,
  isConnectedCalendar,
  OAUTH_COMPLETE_CHANNEL,
} from "@/lib/googleCalendar";
import { useIntegrationsStore } from "@/stores/integrationsStore";
import { useWorkflowStore } from "@/stores/workflowStore";

interface CalendarHttpTool {
  url?: string;
  auth_api_key_id?: string | null;
  oauth_connection_id?: string | null;
}

function httpToolsOf(data: unknown): CalendarHttpTool[] {
  const tools = (data as { http_tools?: unknown }).http_tools;
  return Array.isArray(tools) ? (tools as CalendarHttpTool[]) : [];
}

/** One-click Google Calendar card, shown only while the canvas contains a calendar tool. */
export function GoogleCalendarConnect() {
  const nodes = useWorkflowStore((s) => s.nodes);
  const isDirty = useWorkflowStore((s) => s.isDirty);
  const connections = useIntegrationsStore((s) => s.oauthConnections);
  const fetchConnections = useIntegrationsStore((s) => s.fetchOAuthConnections);

  const [loaded, setLoaded] = useState(false);
  const [starting, setStarting] = useState(false);
  const [pendingId, setPendingId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const cardRef = useRef<HTMLDivElement | null>(null);
  const popupRef = useRef<Window | null>(null);

  const calendarTools = nodes.flatMap((n) => httpToolsOf(n.data).filter(isCalendarTool));
  const hasCalendar = calendarTools.length > 0;
  const connected = connections.filter(isConnectedCalendar);
  const firstConnected = connected[0];
  const attached =
    hasCalendar &&
    calendarTools.every((tool) => connected.some((c) => c.id === tool.oauth_connection_id));

  const attach = useCallback((connectionId: string) => {
    const { nodes: current, updateNodeData } = useWorkflowStore.getState();
    for (const node of current) {
      const tools = httpToolsOf(node.data);
      if (!tools.some(isCalendarTool)) continue;
      updateNodeData(node.id, {
        http_tools: tools.map((tool) =>
          isCalendarTool(tool) ? { ...tool, oauth_connection_id: connectionId } : tool,
        ),
      } as Parameters<typeof updateNodeData>[1]);
    }
  }, []);

  useEffect(() => {
    if (!hasCalendar) return;
    if (!getStoredToken()) {
      setLoaded(true);
      return;
    }
    void fetchConnections().finally(() => setLoaded(true));
  }, [hasCalendar, fetchConnections]);

  // Copilot messages scroll, so bring the card into view when it appears.
  useEffect(() => {
    if (loaded && hasCalendar) cardRef.current?.scrollIntoView({ block: "nearest" });
  }, [loaded, hasCalendar]);

  // While the Google window is open, re-check when it reports back or this tab regains focus.
  useEffect(() => {
    if (!pendingId) return;
    let cancelled = false;
    const check = async () => {
      await fetchConnections();
      if (cancelled) return;
      const conn = useIntegrationsStore
        .getState()
        .oauthConnections.find((c) => c.id === pendingId);
      if (!conn) return;
      if (isConnectedCalendar(conn)) {
        attach(conn.id);
        popupRef.current = null;
        setPendingId(null);
      } else if (conn.status === "error") {
        setError("Google Calendar was not connected. Please try again.");
        popupRef.current = null;
        setPendingId(null);
      }
    };
    const onEvent = () => void check();
    const channel = new BroadcastChannel(OAUTH_COMPLETE_CHANNEL);
    channel.onmessage = onEvent;
    window.addEventListener("focus", onEvent);
    const timer = window.setInterval(() => {
      if (popupRef.current && popupRef.current.closed) {
        popupRef.current = null;
        void check().finally(() => {
          if (!cancelled) setPendingId(null);
        });
      }
    }, 500);
    return () => {
      cancelled = true;
      channel.close();
      window.removeEventListener("focus", onEvent);
      window.clearInterval(timer);
    };
  }, [pendingId, fetchConnections, attach]);

  async function handleConnect() {
    setError(null);
    if (!getStoredToken()) {
      setError("Sign in first (top-right), then connect your calendar.");
      return;
    }
    // Must open synchronously inside the click, or the browser blocks the popup.
    const popup = window.open("about:blank", "google-calendar-connect", "popup,width=520,height=700");
    if (!popup) {
      setError("Your browser blocked the Google window. Allow pop-ups for this site and try again.");
      return;
    }
    popupRef.current = popup;
    setStarting(true);
    try {
      const res = await connectGoogleCalendar(`${window.location.origin}/oauth/complete`);
      setPendingId(res.connection_id);
      popup.location.href = res.authorize_url;
    } catch (err) {
      popup.close();
      popupRef.current = null;
      setError(err instanceof Error ? err.message : "Failed to connect Google Calendar");
    } finally {
      setStarting(false);
    }
  }

  if (!hasCalendar || !loaded) return null;

  const buttonClass =
    "inline-flex items-center gap-1.5 rounded bg-sky-600 px-3 py-1.5 text-[11px] font-semibold text-white transition-colors hover:bg-sky-500 disabled:cursor-not-allowed disabled:opacity-50";

  return (
    <div
      ref={cardRef}
      className="mr-auto flex max-w-[85%] flex-wrap items-center gap-2.5 rounded-lg border border-sky-500/35 bg-sky-950/30 px-3 py-2 text-slate-200"
    >
      {attached ? (
        <>
          <CalendarCheck className="h-4 w-4 text-emerald-400" />
          <span>
            Google Calendar connected.
            {isDirty ? " Save the workflow, then press Run Live." : " Press Run Live to use it."}
          </span>
          {isDirty && (
            <button
              type="button"
              onClick={() => window.dispatchEvent(new CustomEvent("workflow:save-request"))}
              className={buttonClass}
            >
              <Save className="h-3.5 w-3.5" />
              Save workflow
            </button>
          )}
        </>
      ) : firstConnected ? (
        <>
          <span>Your Google Calendar is connected but not used by this workflow yet.</span>
          <button type="button" onClick={() => attach(firstConnected.id)} className={buttonClass}>
            <CalendarCheck className="h-3.5 w-3.5" />
            Use my calendar
          </button>
        </>
      ) : (
        <>
          <span>This workflow needs to read your Google Calendar (read-only).</span>
          <button
            type="button"
            disabled={starting}
            onClick={() => void handleConnect()}
            className={buttonClass}
          >
            {starting ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : (
              <CalendarPlus className="h-3.5 w-3.5" />
            )}
            {pendingId ? "Waiting for Google — open again" : "Connect Google Calendar"}
          </button>
        </>
      )}
      {error && <p className="w-full text-[11px] text-rose-300">{error}</p>}
    </div>
  );
}
