import type { OAuthConnectionRecord } from "@/lib/api";

export const OAUTH_COMPLETE_CHANNEL = "oauth-complete";

const CALENDAR_API_PREFIX = "https://www.googleapis.com/calendar/";
const CALENDAR_SCOPES = new Set(
  ["calendar", "calendar.readonly", "calendar.events", "calendar.events.readonly"].map(
    (scope) => `https://www.googleapis.com/auth/${scope}`,
  ),
);

interface HttpToolLike {
  url?: string;
  auth_api_key_id?: string | null;
  oauth_connection_id?: string | null;
}

/** Calendar tools that authenticate through OAuth (a manual API key is left alone). */
export function isCalendarTool(tool: HttpToolLike): boolean {
  return Boolean(tool.url?.startsWith(CALENDAR_API_PREFIX)) && !tool.auth_api_key_id;
}

export function isConnectedCalendar(conn: OAuthConnectionRecord): boolean {
  return (
    conn.provider === "google" &&
    conn.status === "connected" &&
    conn.scopes.some((scope) => CALENDAR_SCOPES.has(scope))
  );
}
