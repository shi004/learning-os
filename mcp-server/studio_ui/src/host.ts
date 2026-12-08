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
