// Backend REST & Server-Sent Events (SSE) Streaming Client

export async function fetchInfo() {
  const res = await fetch("/api/info");
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return res.json();
}

export async function fetchCapabilities() {
  const res = await fetch("/api/capabilities");
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return res.json();
}

export async function updateMount(id, mounted) {
  const res = await fetch("/api/mount", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ id, mounted }),
  });
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return res.json();
}

export async function uploadImageFile(file) {
  const safeName = (file.name || "pasted.png").replace(/\s+/g, "_");
  const res = await fetch("/api/upload", {
    method: "POST",
    headers: { "X-Filename": encodeURIComponent(safeName) },
    body: file,
  });
  const data = await res.json();
  if (!res.ok || !data.path) throw new Error(data.error || "图片上传失败");
  return { name: safeName, path: data.path };
}

export async function deleteBackendSession(sessionId) {
  try {
    await fetch("/api/session/delete", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ session_id: sessionId }),
    });
  } catch {
    // non-fatal cleanup
  }
}

export async function exportAssessmentReport(assessmentId, format, reportText) {
  const res = await fetch("/api/export", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      assessment_id: assessmentId,
      format,
      report_text: reportText,
    }),
  });
  return res.json();
}

export async function fetchRuns(limit = 50) {
  const res = await fetch(`/api/runs?limit=${limit}`);
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return res.json();
}

export async function fetchRunDetail(assessmentId) {
  const res = await fetch(`/api/run?id=${encodeURIComponent(assessmentId)}`);
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
  return data;
}

export async function fetchImageStats(imagePath) {
  const res = await fetch(`/api/image-stats?path=${encodeURIComponent(imagePath)}`);
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
  return data;
}

export function imageUrl(path) {
  return `/api/image?path=${encodeURIComponent(path || "")}`;
}

export function downloadUrl(path) {
  return `/api/download?path=${encodeURIComponent(path || "")}`;
}

/**
 * Stream chat completion via SSE (/api/chat/stream).
 * Calls handlers: onToolCall(ev), onToolResult(ev), onDelta(chunk), onDone(payload), onError(err).
 */
export async function streamChat(sessionId, message, handlers = {}, regenerate = false, scenarioId) {
  const res = await fetch("/api/chat/stream", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ session_id: sessionId, message, regenerate, scenario_id: scenarioId }),
  });

  if (!res.ok || !res.body) {
    let msg = `HTTP ${res.status}`;
    try {
      const errJson = await res.json();
      msg = errJson.error || msg;
    } catch {}
    throw new Error(msg);
  }

  const reader = res.body.getReader();
  const decoder = new TextDecoder("utf-8");
  let buffer = "";

  const processBlock = (block) => {
    if (!block.trim()) return;
    let eventName = "message";
    const dataLines = [];
    for (const line of block.split("\n")) {
      if (line.startsWith("event:")) {
        eventName = line.slice(6).trim();
      } else if (line.startsWith("data:")) {
        dataLines.push(line.slice(5).trim());
      }
    }
    if (!dataLines.length) return;
    let payload;
    try {
      payload = JSON.parse(dataLines.join("\n"));
    } catch {
      return;
    }

    if (eventName === "tool_call" && handlers.onToolCall) {
      handlers.onToolCall(payload);
    } else if (eventName === "tool_result" && handlers.onToolResult) {
      handlers.onToolResult(payload);
    } else if (eventName === "text_delta" && handlers.onDelta) {
      handlers.onDelta(payload.delta || "");
    } else if (eventName === "done" && handlers.onDone) {
      handlers.onDone(payload);
    } else if (eventName === "error" && handlers.onError) {
      handlers.onError(new Error(payload.error || "流式请求出错"));
    }
  };

  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let sepIdx;
    while ((sepIdx = buffer.indexOf("\n\n")) !== -1) {
      const block = buffer.slice(0, sepIdx);
      buffer = buffer.slice(sepIdx + 2);
      processBlock(block);
    }
  }
  buffer += decoder.decode();
  if (buffer.trim()) processBlock(buffer);
}

export async function fetchSettings() {
  const res = await fetch("/api/settings");
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
  return data;
}

export async function saveSettings(values) {
  const res = await fetch("/api/settings", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(values),
  });
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
  return data;
}

// 桌面客户端：用系统默认程序打开导出的报告（target="report"），或在访达中打开数据目录（target="data"）
export async function openLocalFile(target, path = "") {
  const res = await fetch("/api/open-file", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ target, path }),
  });
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
  return data;
}
