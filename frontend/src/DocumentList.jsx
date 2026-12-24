import { useCallback, useEffect, useState } from "react";
import { deleteDocument, getDocuments } from "./api";

/** The documents in this visitor's workspace, to open again or delete. */
export default function DocumentList({ onOpen }) {
  const [documents, setDocuments] = useState([]);
  const [expiresAt, setExpiresAt] = useState(null);
  const [error, setError] = useState(null);

  const load = useCallback(
    () =>
      getDocuments().then(
        (list) => {
          setDocuments(list.documents);
          setExpiresAt(list.expires_at);
        },
        (err) => setError(err.message),
      ),
    [],
  );

  useEffect(() => {
    load();
  }, [load]);

  async function remove(doc) {
    setError(null);
    try {
      await deleteDocument(doc.document_id);
    } catch (err) {
      setError(err.message);
    }
    load();
  }

  return (
    <section className="mt-6 text-sm">
      {documents.length > 0 && (
        <>
          <h3 className="mb-2 font-semibold text-slate-700">Your documents</h3>
          <ul className="divide-y divide-slate-100 rounded-2xl bg-white shadow-lg ring-1 ring-slate-200">
            {documents.map((doc) => {
              const name = doc.filename || "Pasted text";
              return (
                <li key={doc.document_id} className="flex items-center gap-2 px-4 py-2">
                  <button
                    onClick={() => onOpen(doc)}
                    className="min-w-0 flex-1 text-left transition hover:text-emerald-700"
                  >
                    <span className="block truncate font-medium">{name}</span>
                    <span className="text-xs text-slate-400">
                      {doc.num_chars.toLocaleString()} characters
                    </span>
                  </button>
                  <button
                    onClick={() => remove(doc)}
                    aria-label={`Delete ${name}`}
                    className="shrink-0 rounded-lg px-2 py-1 text-xs text-slate-500 ring-1 ring-slate-200 transition hover:bg-red-50 hover:text-red-700"
                  >
                    Delete
                  </button>
                </li>
              );
            })}
          </ul>
        </>
      )}
      {error && (
        <p role="alert" className="mt-2 text-red-700">
          {error}
        </p>
      )}
      <p className="mt-3 text-xs text-slate-400">
        Only this browser can open your documents.{" "}
        {expiresAt
          ? `They can be used until ${new Date(expiresAt).toLocaleString([], {
              dateStyle: "medium",
              timeStyle: "short",
            })}, and are then deleted.`
          : "They can be used for 24 hours and are then deleted."}
      </p>
    </section>
  );
}
