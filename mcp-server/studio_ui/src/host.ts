import { App } from "@modelcontextprotocol/ext-apps/app-with-deps";
import { operate } from "./controller";
import { hydrateMermaidBlocks } from "./markdown";
import { app, content, runtime, setStatus } from "./state";

const systemColorScheme = window.matchMedia("(prefers-color-scheme: dark)");
export function mermaidIsDark() {
  const theme = document.documentElement.dataset.theme;
  return theme ? theme === "dark" : systemColorScheme.matches;
}
systemColorScheme.addEventListener("change", () => {
  if (!runtime.tornDown && !document.documentElement.dataset.theme) {
    void hydrateMermaidBlocks(content, mermaidIsDark());
  }
});

export function responseData<T>(result: Awaited<ReturnType<App["callServerTool"]>>): T {
  const text = result.content?.find((part) => part.type === "text")?.text;
  if (result.isError) throw new Error(text ?? "服务端未能完成本次请求。");
  if (result.structuredContent) return result.structuredContent as T;
  if (text) return JSON.parse(text) as T;
  throw new Error("服务端未返回有效数据。");
}

export async function call<T>(name: string, args: Record<string, unknown>) {
  return responseData<T>(await app.callServerTool({ name, arguments: args }));
}

export function canMessageChat() {
  return Boolean(app.getHostCapabilities()?.message);
}

export async function postChatMessage(message: string) {
  const result = await app.sendMessage({ role: "user", content: [{ type: "text", text: message }] });
  if (result.isError) throw new Error("当前宿主未能发送消息到对话。");
}

export function sendChatMessage(message: string, successText = "已发送到对话窗口，可继续与导师深挖。") {
  return operate(async () => {
    await postChatMessage(message);
    setStatus(successText, "success");
  }, "正在发送到对话…");
}

export function safeExternalUrl(raw: string): string | null {
  const trimmed = raw.trim();
  if (!trimmed) return null;
  try {
    const parsed = new URL(trimmed);
    if (parsed.protocol === "http:" || parsed.protocol === "https:") return parsed.href;
  } catch {
    return null;
  }
  return null;
}

export async function openExternalLink(rawUrl: string) {
  const url = safeExternalUrl(rawUrl);
  if (!url) {
    setStatus("已拦截不安全的链接协议。", "error");
    return;
  }
  const copyFallback = async (reason?: string) => {
    try {
      if (navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(url);
        setStatus((reason ? reason + "，" : "") + "已复制链接到剪贴板：" + url, "info");
        return;
      }
    } catch {
      // Clipboard may be unavailable inside restricted sandboxes.
    }
    setStatus((reason ? reason + "，请手动打开：" : "请手动打开链接：") + url, "info");
  };
  if (!runtime.connected) {
    await copyFallback("尚未连接宿主");
    return;
  }
  const caps = app.getHostCapabilities();
  if (caps && !caps.openLinks) {
    await copyFallback("当前宿主不支持直接打开外部链接");
    return;
  }
  try {
    const result = await app.openLink({ url });
    if (result?.isError) {
      await copyFallback("宿主未允许打开该外链");
    }
  } catch {
    await copyFallback("无法直接唤起浏览器");
  }
}
