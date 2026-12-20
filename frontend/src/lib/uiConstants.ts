export const PROVIDER_MODELS: Record<string, { id: string; label: string }[]> = {
  deepseek: [
    { id: "deepseek-chat", label: "deepseek-chat (V3)" },
    { id: "deepseek-reasoner", label: "deepseek-reasoner (R1)" },
  ],
  openai: [
    { id: "gpt-4o-mini", label: "gpt-4o-mini" },
    { id: "gpt-4o", label: "gpt-4o" },
    { id: "o3-mini", label: "o3-mini" },
    { id: "gpt-4.1-mini", label: "gpt-4.1-mini" },
  ],
  anthropic: [
    { id: "claude-3-5-sonnet-20241022", label: "Claude 3.5 Sonnet" },
    { id: "claude-3-5-haiku-20241022", label: "Claude 3.5 Haiku" },
    { id: "claude-3-7-sonnet-20250219", label: "Claude 3.7 Sonnet" },
  ],
  google: [
    { id: "gemini-2.5-flash", label: "Gemini 2.5 Flash" },
    { id: "gemini-2.5-pro", label: "Gemini 2.5 Pro" },
    { id: "gemini-2.0-flash", label: "Gemini 2.0 Flash" },
  ],
  groq: [
    { id: "llama-3.3-70b-versatile", label: "Llama 3.3 70B" },
    { id: "deepseek-r1-distill-llama-70b", label: "DeepSeek R1 Distill 70B" },
  ],
  mistral: [
    { id: "mistral-large-latest", label: "Mistral Large" },
    { id: "mistral-small-latest", label: "Mistral Small" },
  ],
  openrouter: [
    { id: "deepseek/deepseek-chat", label: "DeepSeek Chat (OR)" },
    { id: "anthropic/claude-3.5-sonnet", label: "Claude 3.5 Sonnet (OR)" },
    { id: "openai/gpt-4o-mini", label: "GPT-4o Mini (OR)" },
  ],
};

export const PROVIDER_LABELS: Record<string, string> = {
  deepseek: "DeepSeek",
  openai: "OpenAI",
  anthropic: "Anthropic",
  google: "Google Gemini",
  groq: "Groq",
  mistral: "Mistral",
  openrouter: "OpenRouter",
  custom: "Custom",
};

export const TOOL_KINDS = ["mcp", "openapi", "rag", "http", "image"] as const;

export type CollectionColor = "sky" | "emerald" | "amber" | "violet" | "rose" | "slate";

export interface CollectionColorMeta {
  id: CollectionColor;
  label: string;
  dot: string;
  swatch: string;
  badge: string;
  activePill: string;
}

export const COLLECTION_COLORS: CollectionColorMeta[] = [
  {
    id: "sky",
    label: "Sky",
    dot: "bg-sky-400",
    swatch: "bg-sky-500",
    badge: "border-sky-500/30 bg-sky-500/15 text-sky-300",
    activePill: "border-sky-500 bg-sky-500/20 text-sky-200",
  },
  {
    id: "emerald",
    label: "Emerald",
    dot: "bg-emerald-400",
    swatch: "bg-emerald-500",
    badge: "border-emerald-500/30 bg-emerald-500/15 text-emerald-300",
    activePill: "border-emerald-500 bg-emerald-500/20 text-emerald-200",
  },
  {
    id: "amber",
    label: "Amber",
    dot: "bg-amber-400",
    swatch: "bg-amber-500",
    badge: "border-amber-500/30 bg-amber-500/15 text-amber-300",
    activePill: "border-amber-500 bg-amber-500/20 text-amber-200",
  },
  {
    id: "violet",
    label: "Violet",
    dot: "bg-violet-400",
    swatch: "bg-violet-500",
    badge: "border-violet-500/30 bg-violet-500/15 text-violet-300",
    activePill: "border-violet-500 bg-violet-500/20 text-violet-200",
  },
  {
    id: "rose",
    label: "Rose",
    dot: "bg-rose-400",
    swatch: "bg-rose-500",
    badge: "border-rose-500/30 bg-rose-500/15 text-rose-300",
    activePill: "border-rose-500 bg-rose-500/20 text-rose-200",
  },
  {
    id: "slate",
    label: "Slate",
    dot: "bg-slate-400",
    swatch: "bg-slate-500",
    badge: "border-slate-600/40 bg-slate-700/30 text-slate-300",
    activePill: "border-slate-500 bg-slate-700/50 text-slate-100",
  },
];

const DEFAULT_COLLECTION_COLOR_META: CollectionColorMeta = {
  id: "sky",
  label: "Sky",
  dot: "bg-sky-400",
  swatch: "bg-sky-500",
  badge: "border-sky-500/30 bg-sky-500/15 text-sky-300",
  activePill: "border-sky-500 bg-sky-500/20 text-sky-200",
};

export function getCollectionColorMeta(color: string | null | undefined): CollectionColorMeta {
  return COLLECTION_COLORS.find((c) => c.id === color) ?? DEFAULT_COLLECTION_COLOR_META;
}
