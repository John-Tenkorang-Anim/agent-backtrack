import { useMutation } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../api";
import { Button, Card, CodeBlock, ErrorBox, PageHeader, Value } from "../components/ui";

const SUGGESTIONS = [
  "What did cleanup-agent do?",
  "Which agent sessions deleted rows today?",
  "How many orders have a total of zero right now?",
  "Who changed order 812's total?",
  "What did the guardrails block?",
  "Which transactions changed more than 50 rows?",
];

export function AskPage() {
  const [question, setQuestion] = useState("");
  const ask = useMutation({ mutationFn: (q: string) => api.ask(q) });
  const a = ask.data;
  const submit = (q: string) => {
    setQuestion(q);
    if (q.trim()) ask.mutate(q.trim());
  };
  return (
    <>
      <PageHeader
        title="Ask"
        subtitle="Plain-English questions about your data and its history. Answered with validated, read-only SQL."
      />
      <form
        className="flex gap-2"
        onSubmit={(e) => {
          e.preventDefault();
          submit(question);
        }}
      >
        <input
          className="flex-1 rounded-lg border-0 px-4 py-2.5 text-sm shadow-sm ring-1 ring-inset ring-slate-300 focus:ring-2 focus:ring-slate-600"
          placeholder="What did cleanup-agent do?"
          value={question}
          onChange={(e) => setQuestion(e.target.value)}
        />
        <Button variant="primary" type="submit" disabled={ask.isPending || !question.trim()}>
          {ask.isPending ? "Thinking…" : "Ask"}
        </Button>
      </form>
      <div className="mt-3 flex flex-wrap gap-2">
        {SUGGESTIONS.map((s) => (
          <button
            key={s}
            type="button"
            onClick={() => submit(s)}
            className="rounded-full bg-white px-3 py-1 text-xs text-slate-700 ring-1 ring-slate-300 hover:bg-slate-50"
          >
            {s}
          </button>
        ))}
      </div>
      <div className="mt-6 space-y-4">
        {ask.error && <ErrorBox error={ask.error} />}
        {a && (
          <>
            <Card className="border-l-4 border-l-emerald-500 px-5 py-4">
              <p className="mb-1 text-xs font-medium uppercase tracking-wide text-slate-400">Answer</p>
              <p className="whitespace-pre-line text-sm leading-relaxed text-slate-900">{a.answer}</p>
            </Card>
            <div>
              <p className="mb-1 text-xs font-medium text-slate-500">
                SQL {a.reasoning && `· ${a.reasoning}`} {a.attempts > 1 && "· (corrected after one failed attempt)"}
              </p>
              <CodeBlock code={a.sql} />
            </div>
            <Card className="overflow-x-auto">
              <table className="w-full text-left text-xs">
                <thead className="bg-slate-50 text-slate-500">
                  <tr>
                    {a.columns.map((c) => (
                      <th key={c} className="whitespace-nowrap px-3 py-2 font-medium">
                        {c}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {a.rows.map((r, i) => (
                    <tr key={i}>
                      {r.map((v, j) => (
                        <td key={j} className="max-w-xs px-3 py-1.5 align-top">
                          <Value v={v} />
                        </td>
                      ))}
                    </tr>
                  ))}
                </tbody>
              </table>
              <p className="px-3 py-2 text-[11px] text-slate-400">
                {a.rows.length} row(s){a.truncated && " (limited to 200)"}
              </p>
            </Card>
          </>
        )}
      </div>
    </>
  );
}
