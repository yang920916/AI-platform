// 把 /api/chat 的 SSE 串流拆成一個一個事件。不碰 DOM，所以可以直接用 Node 測試。

// 餵進文字片段；每湊滿一個事件（以空白行結尾）就呼叫 onEvent。壞掉的事件略過，不讓整段回答中斷。
export function createSseParser(onEvent) {
  let buffer = "";
  return {
    feed(chunk) {
      buffer = (buffer + chunk).replace(/\r\n/g, "\n");
      for (;;) {
        const boundary = buffer.indexOf("\n\n");
        if (boundary < 0) break;
        const block = buffer.slice(0, boundary);
        buffer = buffer.slice(boundary + 2);
        const data = block
          .split("\n")
          .filter((line) => line.startsWith("data:"))
          .map((line) => line.slice(5).replace(/^ /, ""))
          .join("\n");
        if (!data) continue;
        let event;
        try {
          event = JSON.parse(data);
        } catch (_error) {
          continue;
        }
        onEvent(event);
      }
    },
    flush() {
      if (buffer.trim()) this.feed("\n\n");
    },
  };
}

// 讀完整個回應。TextDecoder 用 stream 模式，中文字被切在兩個網路片段之間也不會變亂碼。
export async function readEvents(response, onEvent) {
  const reader = response.body.getReader();
  const decoder = new TextDecoder("utf-8");
  const parser = createSseParser(onEvent);
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    parser.feed(decoder.decode(value, { stream: true }));
  }
  parser.feed(decoder.decode());
  parser.flush();
}
