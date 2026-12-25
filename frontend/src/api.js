// "/api" works in local dev (Vite proxy) and in the single-container deploy.
// Set VITE_API_URL at build time only if the API lives on another port of the
// same site. On another site the browser would not send the workspace cookie.
export const API_BASE = (import.meta.env.VITE_API_URL || "/api").replace(/\/$/, "");

/** Extract a human-readable message from a FastAPI error response. */
async function errorDetail(res) {
  try {
    const data = await res.json();
    if (typeof data.detail === "string") return data.detail;
    if (Array.isArray(data.detail) && data.detail[0]?.msg) return data.detail[0].msg;
  } catch {
    // fall through to a generic message
  }
  return `Something went wrong (HTTP ${res.status}).`;
}

/** Call the API with the workspace cookie. Throws an Error the UI can show. */
async function request(path, options) {
  const res = await fetch(`${API_BASE}${path}`, { credentials: "include", ...options });
  if (!res.ok) throw new Error(await errorDetail(res));
  return res.status === 204 ? null : res.json();
}

function postJson(path, body) {
  return request(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

function postDocument(field, value) {
  const form = new FormData();
  form.append(field, value);
  return request("/documents", { method: "POST", body: form });
}

/** GET /health → returns the status string ("ok"). */
export async function getHealth() {
  return (await request("/health")).status;
}

/** POST /documents with a PDF file. Resolves to the document payload. */
export const uploadFile = (file) => postDocument("file", file);

/** POST /documents with raw text. Resolves to the document payload. */
export const uploadText = (text) => postDocument("text", text);

/** GET /documents → { documents: [...], expires_at } of this visitor. */
export const getDocuments = () => request("/documents");

/** GET /documents/{id} → also says how far the search is prepared. */
export const getDocument = (documentId) => request(`/documents/${documentId}`);

/** DELETE /documents/{id}, with its questions and answers. */
export const deleteDocument = (documentId) =>
  request(`/documents/${documentId}`, { method: "DELETE" });

/** POST /ask — resolves to { interaction_id, answer, refused, sentences, sources, ... }. */
export const askQuestion = (documentId, question) =>
  postJson("/ask", { document_id: documentId, question });

/** POST /feedback — attach a 👍/👎 ("up" | "down") to an interaction. */
export const sendFeedback = (interactionId, feedback) =>
  postJson("/feedback", { interaction_id: interactionId, feedback });

/** GET /stats — dashboard metrics of this visitor. */
export const getStats = () => request("/stats");
