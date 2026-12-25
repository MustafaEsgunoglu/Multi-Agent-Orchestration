"use client";

import { useParams, useRouter } from "next/navigation";
import { useEffect } from "react";

import { NodePalette } from "@/components/canvas/NodePalette";
import { WorkflowCanvas } from "@/components/canvas/WorkflowCanvas";
import { CopilotPanel } from "@/components/copilot/CopilotPanel";
import { NodeInspector } from "@/components/panels/NodeInspector";
import { getStoredToken, getWorkflowById } from "@/lib/api";
import { useNodePoolStore } from "@/stores/nodePoolStore";
import { useWorkflowStore } from "@/stores/workflowStore";

const UUID_REGEX =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export default function StudioPage() {
  const params = useParams<{ workflowId: string }>();
  const router = useRouter();
  const createNewWorkflow = useWorkflowStore((s) => s.createNewWorkflow);
  const loadTemplateById = useWorkflowStore((s) => s.loadTemplateById);
  const loadSavedWorkflow = useWorkflowStore((s) => s.loadSavedWorkflow);
  const fetchPool = useNodePoolStore((s) => s.fetchPool);

  useEffect(() => {
    if (getStoredToken()) {
      void fetchPool();
    }

    const handleWorkflowSaved = () => {
      if (getStoredToken()) {
        void fetchPool();
      }
    };

    window.addEventListener("workflow:saved", handleWorkflowSaved);
    return () => {
      window.removeEventListener("workflow:saved", handleWorkflowSaved);
    };
  }, [fetchPool]);

  useEffect(() => {
    const wfId = params?.workflowId;
    if (!wfId) return;

    let cancelled = false;

    if (wfId === "new") {
      createNewWorkflow();
    } else if (UUID_REGEX.test(wfId) && getStoredToken()) {
      const store = useWorkflowStore.getState();
      if (store.activeWorkflowId === wfId && !store.isDirty) {
        return;
      }
      void getWorkflowById(wfId)
        .then((rec) => {
          if (cancelled) return;
          loadSavedWorkflow({
            id: rec.id,
            name: rec.name,
            definition: rec.definition,
          });
        })
        .catch(() => {
          if (cancelled) return;
          router.replace("/studio/starter");
        });
    } else {
      loadTemplateById(wfId);
    }

    return () => {
      cancelled = true;
    };
  }, [params?.workflowId, router, createNewWorkflow, loadTemplateById, loadSavedWorkflow]);

  return (
    <div className="flex h-[calc(100vh-3.5rem)] w-full overflow-hidden">
      <NodePalette />
      <div className="flex min-w-0 flex-1 flex-col overflow-hidden">
        <div className="min-h-0 flex-1">
          <WorkflowCanvas />
        </div>
        <CopilotPanel />
      </div>
      <NodeInspector />
    </div>
  );
}
