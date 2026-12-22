"use client";

import { useEffect, useState } from "react";

import { OAUTH_COMPLETE_CHANNEL } from "@/lib/googleCalendar";

/** Landing page of the OAuth popup: tells the studio tab the result, then closes itself. */
export default function OAuthCompletePage() {
  const [ok, setOk] = useState<boolean | null>(null);

  useEffect(() => {
    const connected =
      new URLSearchParams(window.location.search).get("oauth_status") === "connected";
    setOk(connected);
    const channel = new BroadcastChannel(OAUTH_COMPLETE_CHANNEL);
    channel.postMessage("done");
    channel.close();
    if (!connected) return;
    const timer = window.setTimeout(() => window.close(), 800);
    return () => window.clearTimeout(timer);
  }, []);

  return (
    <div className="flex flex-1 flex-col items-center justify-center gap-2 p-8 text-center">
      <h1 className="text-lg font-semibold text-slate-100">
        {ok === null ? "Finishing..." : ok ? "Account connected" : "Connection was not completed"}
      </h1>
      <p className="text-sm text-slate-400">You can close this window and return to the studio.</p>
    </div>
  );
}
