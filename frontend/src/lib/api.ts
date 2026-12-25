import { WorkflowDefinition } from "@/schemas/workflow";

const API_BASE =
  process.env.NEXT_PUBLIC_API_URL?.replace(/\/$/, "") || "http://localhost:8000/api/v1";

export const JWT_STORAGE_KEY = "orchestrator_jwt";

export function getStoredToken(): string | null {
  if (typeof window === "undefined") return null;
  return window.localStorage.getItem(JWT_STORAGE_KEY);
}

export function setStoredToken(token: string): void {
  if (typeof window !== "undefined") {
    window.localStorage.setItem(JWT_STORAGE_KEY, token);
  }
}

export function clearStoredToken(): void {
  if (typeof window !== "undefined") {
    window.localStorage.removeItem(JWT_STORAGE_KEY);
  }
}

function getAuthHeaders(): HeadersInit {
  const token = getStoredToken();
  return {
    "Content-Type": "application/json",
    ...(token ? { Authorization: `Bearer ${token}` } : {}),
  };
}

function handleAuthStatus(status: number): void {
  if (status === 401) {
    clearStoredToken();
    if (typeof window !== "undefined") {
      window.dispatchEvent(new CustomEvent("auth:expired"));
    }
  }
}

async function apiFetch(input: RequestInfo | URL, init?: RequestInit): Promise<Response> {
  const res = await fetch(input, init);
  if (!res.ok) {
    handleAuthStatus(res.status);
  }
  return res;
}

async function parseError(res: Response, fallback: string): Promise<string> {
  const err = await res.json().catch(() => ({ detail: res.statusText }));
  if (err && typeof err === "object" && "detail" in err) {
    const detail = (err as { detail: unknown }).detail;
    if (typeof detail === "string") return detail;
    if (detail) return JSON.stringify(detail);
  }
  return fallback;
}

export interface UserMeRecord {
  user_id: string;
  email: string;
  full_name: string;
  tenant_id: string;
  workspace_id: string;
  role: string;
}

export interface TokenResponse {
  access_token: string;
  token_type: string;
  tenant_id: string;
  workspace_id: string;
}

export interface WorkflowRecord {
  id: string;
  tenant_id: string;
  workspace_id: string;
  name: string;
  description: string | null;
  definition: WorkflowDefinition;
  version: number;
  is_active: boolean;
}

export type PoolNodeType = "supervisor" | "agent" | "tool" | "router" | "human_approval";

export interface PoolNodeUsageInfo {
  workflow_id: string;
  workflow_name: string;
}

export interface NodePoolRecord {
  id: string;
  tenant_id: string;
  workspace_id: string;
  node_type: PoolNodeType;
  name: string;
  description: string | null;
  config: Record<string, unknown>;
  tags: string[];
  version: number;
  usage_count: number;
  used_in_workflows: PoolNodeUsageInfo[];
  created_at: string;
  updated_at: string;
}

export interface ReusedWorkflowSummary {
  id: string;
  name: string;
  description?: string | null;
}

export interface ReusedPoolNodeSummary {
  pool_node_id: string;
  canvas_node_id: string;
  name: string;
  node_type: string;
}

export interface CopilotGenerateResponse {
  action: "reuse_workflow" | "generate_workflow";
  workflow: WorkflowDefinition | null;
  explanation: string;
  reused_workflow?: ReusedWorkflowSummary | null;
  reused_pool_nodes?: ReusedPoolNodeSummary[];
  attempts: number;
  total_tokens: number;
  estimated_cost_usd: number;
}

export interface KnowledgeCollectionRecord {
  id: string;
  tenant_id: string;
  workspace_id: string;
  name: string;
  description: string | null;
  color: string;
  document_count: number;
  created_at: string;
  updated_at: string;
}

export interface KnowledgeDocumentRecord {
  id: string;
  tenant_id: string;
  workspace_id: string;
  collection_id: string | null;
  filename: string;
  content_type: string;
  status: string;
  chunk_count: number;
  created_at: string;
}

export interface RagSearchHitRecord {
  document_id: string;
  collection_id: string | null;
  filename: string;
  chunk_index: number;
  content: string;
  score: number;
}

export interface ApiKeyRecord {
  id: string;
  tenant_id: string;
  workspace_id: string;
  name: string;
  provider: string;
  key_hint: string;
  created_at: string;
}

export type OAuthProvider = "google" | "github" | "slack" | "notion" | "custom";

export interface OAuthProviderPresetRecord {
  provider: OAuthProvider;
  label: string;
  authorization_url: string;
  token_url: string;
  default_scopes: string[];
  platform_configured: boolean;
}

export interface OAuthConnectionRecord {
  id: string;
  tenant_id: string;
  workspace_id: string;
  name: string;
  provider: OAuthProvider | string;
  authorization_url: string;
  token_url: string;
  scopes: string[];
  client_id: string | null;
  token_type: string;
  expires_at: string | null;
  status: "pending" | "connected" | "expired" | "error" | string;
  last_error: string | null;
  has_client_secret: boolean;
  has_access_token: boolean;
  has_refresh_token: boolean;
  created_at: string;
  updated_at: string;
}

export interface OAuthAuthorizeResponse {
  authorize_url: string;
  expires_in: number;
}

export interface McpServerRecord {
  id: string;
  tenant_id: string;
  workspace_id: string;
  name: string;
  transport: "sse" | "stdio";
  endpoint_or_command: string;
  oauth_connection_id?: string | null;
  has_auth_headers: boolean;
  is_active: boolean;
  created_at: string;
}

export interface DiscoveredToolRecord {
  name: string;
  description: string;
  parameters_schema: Record<string, unknown>;
  metadata: Record<string, unknown>;
}

export interface RunAttachment {
  id: string;
  kind: "image" | "document";
  filename: string;
  content_type: string;
  size_bytes: number;
  data_url?: string | null;
  extracted_text?: string | null;
  page_count?: number | null;
  truncated?: boolean;
}

export interface RunArtifact {
  id: string;
  kind: "image" | "file";
  filename: string;
  content_type: string;
  data_url: string;
  model?: string | null;
  prompt?: string | null;
}

export interface ExecutionRunRecord {
  id: string;
  workflow_id: string;
  status: string;
  total_tokens: number;
  estimated_cost_usd: string;
  created_at: string;
  output_payload: Record<string, unknown> | null;
  interrupt_payload?: Record<string, unknown> | null;
  steps?: {
    id: string;
    node_id: string;
    node_type: string;
    status: string;
    prompt_tokens: number;
    completion_tokens: number;
    estimated_cost_usd: string;
    latency_ms: number | null;
  }[];
}

export async function registerAccount(payload: {
  email: string;
  password: string;
  full_name: string;
  organization_name: string;
}): Promise<TokenResponse> {
  const res = await fetch(`${API_BASE}/auth/register`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!res.ok) throw new Error(await parseError(res, "Registration failed"));
  const data = (await res.json()) as TokenResponse;
  setStoredToken(data.access_token);
  return data;
}

export async function loginAccount(payload: {
  email: string;
  password: string;
}): Promise<TokenResponse> {
  const res = await fetch(`${API_BASE}/auth/login`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!res.ok) throw new Error(await parseError(res, "Invalid credentials"));
  const data = (await res.json()) as TokenResponse;
  setStoredToken(data.access_token);
  return data;
}

export async function getMe(): Promise<UserMeRecord | null> {
  if (!getStoredToken()) return null;
  const res = await fetch(`${API_BASE}/auth/me`, {
    headers: getAuthHeaders(),
    cache: "no-store",
  });
  if (res.status === 401 || res.status === 404) {
    clearStoredToken();
    if (typeof window !== "undefined") {
      window.dispatchEvent(new CustomEvent("auth:expired"));
    }
    return null;
  }
  if (!res.ok) return null;
  return res.json();
}

export async function listWorkflows(): Promise<WorkflowRecord[]> {
  const res = await apiFetch(`${API_BASE}/workflows`, {
    headers: getAuthHeaders(),
    cache: "no-store",
  });
  if (!res.ok) throw new Error(await parseError(res, "Failed to load workflows"));
  return res.json();
}

export async function getWorkflowById(workflowId: string): Promise<WorkflowRecord> {
  const res = await apiFetch(`${API_BASE}/workflows/${workflowId}`, {
    headers: getAuthHeaders(),
    cache: "no-store",
  });
  if (!res.ok) throw new Error(await parseError(res, "Workflow not found"));
  return res.json();
}

export async function createWorkflow(payload: {
  name: string;
  description?: string | null;
  definition: WorkflowDefinition;
}): Promise<WorkflowRecord> {
  const res = await apiFetch(`${API_BASE}/workflows`, {
    method: "POST",
    headers: getAuthHeaders(),
    body: JSON.stringify(payload),
  });
  if (!res.ok) throw new Error(await parseError(res, "Failed to save workflow"));
  return res.json();
}

export async function updateWorkflow(
  workflowId: string,
  payload: {
    name?: string;
    description?: string | null;
    definition?: WorkflowDefinition;
  },
): Promise<WorkflowRecord> {
  const res = await apiFetch(`${API_BASE}/workflows/${workflowId}`, {
    method: "PATCH",
    headers: getAuthHeaders(),
    body: JSON.stringify(payload),
  });
  if (!res.ok) throw new Error(await parseError(res, "Failed to update workflow"));
  return res.json();
}

export async function deleteWorkflowRecord(workflowId: string): Promise<void> {
  const res = await apiFetch(`${API_BASE}/workflows/${workflowId}`, {
    method: "DELETE",
    headers: getAuthHeaders(),
  });
  if (!res.ok) throw new Error(await parseError(res, "Failed to delete workflow"));
}

export async function executeWorkflowOnBackend(
  workflowId: string,
  input: Record<string, unknown>,
): Promise<ExecutionRunRecord> {
  const res = await apiFetch(`${API_BASE}/workflows/${workflowId}/execute`, {
    method: "POST",
    headers: getAuthHeaders(),
    body: JSON.stringify({ input }),
  });
  if (!res.ok) throw new Error(await parseError(res, "Workflow execution failed"));
  return res.json();
}

export async function resumeExecutionRun(
  runId: string,
  payload: { action: "approve" | "reject" | "edit"; edited_output?: string },
): Promise<ExecutionRunRecord> {
  const res = await apiFetch(`${API_BASE}/runs/${runId}/resume`, {
    method: "POST",
    headers: getAuthHeaders(),
    body: JSON.stringify(payload),
  });
  if (!res.ok) throw new Error(await parseError(res, "Failed to resume run"));
  return res.json();
}

export async function resumeDevWorkflowRun(payload: {
  definition: WorkflowDefinition;
  thread_id: string;
  action: "approve" | "reject" | "edit";
  edited_output?: string;
}): Promise<{
  status: string;
  thread_id: string;
  output: Record<string, unknown> | null;
  interrupt_payload: Record<string, unknown> | null;
  total_tokens: number;
  total_cost_usd: number;
  step_metrics: { node_id: string; status: string }[];
}> {
  const res = await fetch(`${API_BASE}/workflows/resume-dev`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!res.ok) throw new Error(await parseError(res, "Failed to resume dev run"));
  return res.json();
}

export async function validateWorkflowOnBackend(definition: WorkflowDefinition): Promise<{
  valid: boolean;
  node_count: number;
  edge_count: number;
  recursion_limit: number;
}> {
  const res = await fetch(`${API_BASE}/workflows/validate`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(definition),
  });
  if (!res.ok) throw new Error(await parseError(res, "Validation failed"));
  return res.json();
}

export async function listNodePool(params?: {
  q?: string;
  node_type?: PoolNodeType;
}): Promise<NodePoolRecord[]> {
  const search = new URLSearchParams();
  if (params?.q?.trim()) search.set("q", params.q.trim());
  if (params?.node_type) search.set("node_type", params.node_type);
  const qs = search.toString();
  const res = await apiFetch(`${API_BASE}/node-pool${qs ? `?${qs}` : ""}`, {
    headers: getAuthHeaders(),
    cache: "no-store",
  });
  if (!res.ok) throw new Error(await parseError(res, "Failed to load node pool"));
  return res.json();
}

export async function createPoolNode(payload: {
  node_type: PoolNodeType;
  name: string;
  description?: string | null;
  config: Record<string, unknown>;
  tags?: string[];
}): Promise<NodePoolRecord> {
  const res = await apiFetch(`${API_BASE}/node-pool`, {
    method: "POST",
    headers: getAuthHeaders(),
    body: JSON.stringify(payload),
  });
  if (!res.ok) throw new Error(await parseError(res, "Failed to create pool node"));
  return res.json();
}

export async function updatePoolNode(
  poolNodeId: string,
  payload: {
    name?: string;
    description?: string | null;
    config?: Record<string, unknown>;
    tags?: string[];
  },
): Promise<NodePoolRecord> {
  const res = await apiFetch(`${API_BASE}/node-pool/${poolNodeId}`, {
    method: "PATCH",
    headers: getAuthHeaders(),
    body: JSON.stringify(payload),
  });
  if (!res.ok) throw new Error(await parseError(res, "Failed to update pool node"));
  return res.json();
}

export async function deletePoolNode(poolNodeId: string): Promise<void> {
  const res = await apiFetch(`${API_BASE}/node-pool/${poolNodeId}`, {
    method: "DELETE",
    headers: getAuthHeaders(),
  });
  if (!res.ok) throw new Error(await parseError(res, "Failed to delete pool node"));
}

export async function generateWorkflowWithCopilot(payload: {
  prompt: string;
  provider?: string;
  model?: string;
  existing_workflow?: WorkflowDefinition;
  force_new?: boolean;
  current_workflow_id?: string | null;
}): Promise<CopilotGenerateResponse> {
  const isAuthenticated = Boolean(getStoredToken());
  const endpoint = isAuthenticated
    ? `${API_BASE}/copilot/generate`
    : `${API_BASE}/copilot/generate-dev`;

  const res = await fetch(endpoint, {
    method: "POST",
    headers: getAuthHeaders(),
    body: JSON.stringify({
      provider: "deepseek",
      model: "deepseek-chat",
      ...payload,
    }),
  });
  if (!res.ok) {
    if (isAuthenticated) handleAuthStatus(res.status);
    throw new Error(await parseError(res, "Copilot generation failed"));
  }
  return res.json();
}

export async function listExecutionRuns(): Promise<ExecutionRunRecord[]> {
  const res = await apiFetch(`${API_BASE}/runs`, {
    headers: getAuthHeaders(),
    cache: "no-store",
  });
  if (!res.ok) throw new Error(await parseError(res, "Failed to fetch execution runs"));
  return res.json();
}

function arrayBufferToBase64(buffer: ArrayBuffer): string {
  const bytes = new Uint8Array(buffer);
  const chunkSize = 0x8000;
  let binary = "";
  for (let i = 0; i < bytes.length; i += chunkSize) {
    binary += String.fromCharCode(...bytes.subarray(i, i + chunkSize));
  }
  return btoa(binary);
}

export async function parseRunAttachment(file: File): Promise<RunAttachment> {
  const buffer = await file.arrayBuffer();
  const content_base64 = arrayBufferToBase64(buffer);
  const res = await apiFetch(`${API_BASE}/executions/attachments/parse`, {
    method: "POST",
    headers: getAuthHeaders(),
    body: JSON.stringify({
      filename: file.name,
      content_type: file.type || null,
      content_base64,
    }),
  });
  if (!res.ok) throw new Error(await parseError(res, `Failed to parse '${file.name}'`));
  return res.json();
}

export async function listKnowledgeCollections(): Promise<KnowledgeCollectionRecord[]> {
  const res = await apiFetch(`${API_BASE}/rag/collections`, {
    headers: getAuthHeaders(),
    cache: "no-store",
  });
  if (!res.ok) throw new Error(await parseError(res, "Failed to load knowledge collections"));
  return res.json();
}

export async function createKnowledgeCollection(input: {
  name: string;
  description?: string | null;
  color?: string;
}): Promise<KnowledgeCollectionRecord> {
  const res = await apiFetch(`${API_BASE}/rag/collections`, {
    method: "POST",
    headers: getAuthHeaders(),
    body: JSON.stringify(input),
  });
  if (!res.ok) throw new Error(await parseError(res, "Failed to create knowledge collection"));
  return res.json();
}

export async function updateKnowledgeCollection(
  id: string,
  input: { name?: string; description?: string | null; color?: string },
): Promise<KnowledgeCollectionRecord> {
  const res = await apiFetch(`${API_BASE}/rag/collections/${id}`, {
    method: "PATCH",
    headers: getAuthHeaders(),
    body: JSON.stringify(input),
  });
  if (!res.ok) throw new Error(await parseError(res, "Failed to update knowledge collection"));
  return res.json();
}

export async function deleteKnowledgeCollection(id: string): Promise<void> {
  const res = await apiFetch(`${API_BASE}/rag/collections/${id}`, {
    method: "DELETE",
    headers: getAuthHeaders(),
  });
  if (!res.ok) throw new Error(await parseError(res, "Failed to delete knowledge collection"));
}

export async function listKnowledgeDocuments(params?: {
  collection_id?: string | null;
  uncategorized?: boolean;
}): Promise<KnowledgeDocumentRecord[]> {
  const search = new URLSearchParams();
  if (params?.uncategorized) {
    search.set("uncategorized", "true");
  } else if (params?.collection_id) {
    search.set("collection_id", params.collection_id);
  }
  const qs = search.toString();
  const res = await apiFetch(`${API_BASE}/rag/documents${qs ? `?${qs}` : ""}`, {
    headers: getAuthHeaders(),
    cache: "no-store",
  });
  if (!res.ok) throw new Error(await parseError(res, "Failed to load knowledge documents"));
  return res.json();
}

export async function uploadKnowledgeDocument(input: {
  file?: File;
  filename?: string;
  content_type?: string;
  content_text?: string;
  collection_id?: string | null;
  api_key_id?: string | null;
  embedding_model?: string;
}): Promise<KnowledgeDocumentRecord> {
  const body: Record<string, unknown> = {
    collection_id: input.collection_id ?? null,
  };
  if (input.api_key_id !== undefined) body.api_key_id = input.api_key_id;
  if (input.embedding_model !== undefined) body.embedding_model = input.embedding_model;

  if (input.file) {
    const buffer = await input.file.arrayBuffer();
    body.content_base64 = arrayBufferToBase64(buffer);
    body.filename = input.file.name;
    body.content_type =
      input.file.type ||
      (input.file.name.toLowerCase().endsWith(".pdf") ? "application/pdf" : "text/plain");
  } else {
    body.filename = input.filename;
    body.content_type = input.content_type ?? "text/plain";
    body.content_text = input.content_text;
  }

  const res = await apiFetch(`${API_BASE}/rag/documents`, {
    method: "POST",
    headers: getAuthHeaders(),
    body: JSON.stringify(body),
  });
  if (!res.ok) throw new Error(await parseError(res, "Failed to upload knowledge document"));
  return res.json();
}

export async function updateKnowledgeDocument(
  id: string,
  input: { collection_id: string | null },
): Promise<KnowledgeDocumentRecord> {
  const res = await apiFetch(`${API_BASE}/rag/documents/${id}`, {
    method: "PATCH",
    headers: getAuthHeaders(),
    body: JSON.stringify(input),
  });
  if (!res.ok) throw new Error(await parseError(res, "Failed to update knowledge document"));
  return res.json();
}

export async function deleteKnowledgeDocument(id: string): Promise<void> {
  const res = await apiFetch(`${API_BASE}/rag/documents/${id}`, {
    method: "DELETE",
    headers: getAuthHeaders(),
  });
  if (!res.ok) throw new Error(await parseError(res, "Failed to delete knowledge document"));
}

export async function searchKnowledgeBase(input: {
  query: string;
  top_k?: number;
  collection_ids?: string[];
  api_key_id?: string | null;
  embedding_model?: string;
}): Promise<RagSearchHitRecord[]> {
  const res = await apiFetch(`${API_BASE}/rag/search`, {
    method: "POST",
    headers: getAuthHeaders(),
    body: JSON.stringify(input),
  });
  if (!res.ok) throw new Error(await parseError(res, "Knowledge base search failed"));
  return res.json();
}

export async function listApiKeys(): Promise<ApiKeyRecord[]> {
  const res = await apiFetch(`${API_BASE}/api-keys`, {
    headers: getAuthHeaders(),
    cache: "no-store",
  });
  if (!res.ok) throw new Error(await parseError(res, "Failed to load API keys"));
  return res.json();
}

export async function createApiKey(payload: {
  name: string;
  provider: string;
  api_key: string;
}): Promise<ApiKeyRecord> {
  const res = await apiFetch(`${API_BASE}/api-keys`, {
    method: "POST",
    headers: getAuthHeaders(),
    body: JSON.stringify(payload),
  });
  if (!res.ok) throw new Error(await parseError(res, "Failed to create API key"));
  return res.json();
}

export async function deleteApiKey(id: string): Promise<void> {
  const res = await apiFetch(`${API_BASE}/api-keys/${id}`, {
    method: "DELETE",
    headers: getAuthHeaders(),
  });
  if (!res.ok) throw new Error(await parseError(res, "Failed to delete API key"));
}

export async function listMcpServers(): Promise<McpServerRecord[]> {
  const res = await apiFetch(`${API_BASE}/integrations/mcp-servers`, {
    headers: getAuthHeaders(),
    cache: "no-store",
  });
  if (!res.ok) throw new Error(await parseError(res, "Failed to load MCP servers"));
  return res.json();
}

export async function createMcpServer(payload: {
  name: string;
  transport: "sse" | "stdio";
  endpoint_or_command: string;
  auth_headers?: Record<string, string> | null;
  oauth_connection_id?: string | null;
}): Promise<McpServerRecord> {
  const res = await apiFetch(`${API_BASE}/integrations/mcp-servers`, {
    method: "POST",
    headers: getAuthHeaders(),
    body: JSON.stringify(payload),
  });
  if (!res.ok) throw new Error(await parseError(res, "Failed to create MCP server"));
  return res.json();
}

export async function updateMcpServer(
  id: string,
  payload: {
    name?: string;
    transport?: "sse" | "stdio";
    endpoint_or_command?: string;
    auth_headers?: Record<string, string> | null;
    clear_auth_headers?: boolean;
    oauth_connection_id?: string | null;
    is_active?: boolean;
  },
): Promise<McpServerRecord> {
  const res = await apiFetch(`${API_BASE}/integrations/mcp-servers/${id}`, {
    method: "PATCH",
    headers: getAuthHeaders(),
    body: JSON.stringify(payload),
  });
  if (!res.ok) throw new Error(await parseError(res, "Failed to update MCP server"));
  return res.json();
}

export async function listOAuthPresets(): Promise<OAuthProviderPresetRecord[]> {
  const res = await apiFetch(`${API_BASE}/integrations/oauth-presets`, {
    headers: getAuthHeaders(),
    cache: "no-store",
  });
  if (!res.ok) throw new Error(await parseError(res, "Failed to load OAuth2 presets"));
  return res.json();
}

export async function listOAuthConnections(): Promise<OAuthConnectionRecord[]> {
  const res = await apiFetch(`${API_BASE}/integrations/oauth-connections`, {
    headers: getAuthHeaders(),
    cache: "no-store",
  });
  if (!res.ok) throw new Error(await parseError(res, "Failed to load OAuth2 connections"));
  return res.json();
}

export async function createOAuthConnection(payload: {
  name: string;
  provider: OAuthProvider;
  authorization_url?: string | null;
  token_url?: string | null;
  scopes?: string[] | null;
  client_id?: string | null;
  client_secret?: string | null;
}): Promise<OAuthConnectionRecord> {
  const res = await apiFetch(`${API_BASE}/integrations/oauth-connections`, {
    method: "POST",
    headers: getAuthHeaders(),
    body: JSON.stringify(payload),
  });
  if (!res.ok) throw new Error(await parseError(res, "Failed to create OAuth2 connection"));
  return res.json();
}

export async function updateOAuthConnection(
  id: string,
  payload: {
    name?: string;
    authorization_url?: string | null;
    token_url?: string | null;
    scopes?: string[] | null;
    client_id?: string | null;
    client_secret?: string | null;
    clear_client_secret?: boolean;
  },
): Promise<OAuthConnectionRecord> {
  const res = await apiFetch(`${API_BASE}/integrations/oauth-connections/${id}`, {
    method: "PATCH",
    headers: getAuthHeaders(),
    body: JSON.stringify(payload),
  });
  if (!res.ok) throw new Error(await parseError(res, "Failed to update OAuth2 connection"));
  return res.json();
}

export async function deleteOAuthConnection(id: string): Promise<void> {
  const res = await apiFetch(`${API_BASE}/integrations/oauth-connections/${id}`, {
    method: "DELETE",
    headers: getAuthHeaders(),
  });
  if (!res.ok) throw new Error(await parseError(res, "Failed to delete OAuth2 connection"));
}

export async function authorizeOAuthConnection(
  id: string,
  returnTo?: string,
): Promise<OAuthAuthorizeResponse> {
  const res = await apiFetch(`${API_BASE}/integrations/oauth-connections/${id}/authorize`, {
    method: "POST",
    headers: getAuthHeaders(),
    body: JSON.stringify(returnTo ? { return_to: returnTo } : {}),
  });
  if (!res.ok) throw new Error(await parseError(res, "Failed to start OAuth2 authorization"));
  return res.json();
}

export async function connectGoogleCalendar(
  returnTo: string,
): Promise<OAuthAuthorizeResponse & { connection_id: string }> {
  const res = await apiFetch(`${API_BASE}/integrations/google-calendar/connect`, {
    method: "POST",
    headers: getAuthHeaders(),
    body: JSON.stringify({ return_to: returnTo }),
  });
  if (!res.ok) throw new Error(await parseError(res, "Failed to connect Google Calendar"));
  return res.json();
}

export async function refreshOAuthConnection(id: string): Promise<OAuthConnectionRecord> {
  const res = await apiFetch(`${API_BASE}/integrations/oauth-connections/${id}/refresh`, {
    method: "POST",
    headers: getAuthHeaders(),
  });
  if (!res.ok) throw new Error(await parseError(res, "Failed to refresh OAuth2 token"));
  return res.json();
}

export async function deleteMcpServer(id: string): Promise<void> {
  const res = await apiFetch(`${API_BASE}/integrations/mcp-servers/${id}`, {
    method: "DELETE",
    headers: getAuthHeaders(),
  });
  if (!res.ok) throw new Error(await parseError(res, "Failed to delete MCP server"));
}

export async function listMcpServerTools(serverId: string): Promise<{
  server_id: string;
  tool_count: number;
  tools: DiscoveredToolRecord[];
}> {
  const res = await apiFetch(`${API_BASE}/integrations/mcp-servers/${serverId}/tools`, {
    headers: getAuthHeaders(),
    cache: "no-store",
  });
  if (!res.ok) throw new Error(await parseError(res, "Failed to discover MCP server tools"));
  return res.json();
}

export async function previewOpenApiTools(payload: {
  spec?: Record<string, unknown>;
  spec_url?: string;
  base_url?: string;
}): Promise<{
  tool_count: number;
  tools: DiscoveredToolRecord[];
}> {
  const res = await apiFetch(`${API_BASE}/integrations/openapi/preview-tools`, {
    method: "POST",
    headers: getAuthHeaders(),
    body: JSON.stringify(payload),
  });
  if (!res.ok) throw new Error(await parseError(res, "Failed to preview OpenAPI tools"));
  return res.json();
}

export async function streamDevWorkflowRun(
  definition: WorkflowDefinition,
  input: Record<string, unknown>,
  onEvent: (event: string, data: Record<string, unknown>) => void,
  signal?: AbortSignal,
): Promise<void> {
  const res = await fetch(`${API_BASE}/workflows/stream-dev`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ definition, input }),
    signal,
  });
  if (!res.ok || !res.body) {
    throw new Error(await parseError(res, `Stream failed (${res.status})`));
  }

  const processBlock = (block: string) => {
    let eventName = "message";
    const dataLines: string[] = [];
    for (const line of block.split("\n")) {
      if (line.startsWith("event:")) eventName = line.slice(6).trim();
      if (line.startsWith("data:")) dataLines.push(line.slice(5).trim());
    }
    if (dataLines.length > 0) {
      try {
        onEvent(eventName, JSON.parse(dataLines.join("\n")) as Record<string, unknown>);
      } catch {
        // Ignore malformed SSE JSON chunks cleanly.
      }
    }
  };

  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";

  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) {
        buffer += decoder.decode();
        break;
      }
      buffer = (buffer + decoder.decode(value, { stream: true })).replace(/\r\n/g, "\n");

      const blocks = buffer.split("\n\n");
      buffer = blocks.pop() || "";

      for (const block of blocks) {
        processBlock(block);
      }
    }

    const trailing = buffer.replace(/\r\n/g, "\n").trim();
    if (trailing) {
      for (const block of trailing.split("\n\n")) {
        processBlock(block);
      }
    }
  } finally {
    reader.releaseLock();
  }
}
