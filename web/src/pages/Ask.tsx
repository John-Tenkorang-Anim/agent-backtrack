import { useMutation } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../api";
import { Button, CodeBlock, ErrorBox, Label, PageHeader, Prose, TABLE, TD, TH, Value } from "../components/ui";

const SUGGESTIONS = [
  "What did cleanup-agent do?",
  "Which agent sessions deleted rows today?",
  "How many orders have a total of zero right now?",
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
        subtitle="Questions about your data and its history, in plain English. Answered with read-only SQL you can inspect."
      />
      <form
        className="flex max-w-3xl gap-2"
        onSubmit={(e) => {
          e.preventDefault();
          submit(question);
        }}
      >
        <input
          className="h-9 flex-1 rounded-md border border-neutral-300 px-3 text-sm placeholder:text-neutral-400 focus:border-neutral-500 focus:outline-none"
          placeholder="What did cleanup-agent do?"
          value={question}
          onChange={(e) => setQuestion(e.target.value)}
          aria-label="Question"
        />
        <Button variant="primary" type="submit" className="!h-9 px-4" disabled={ask.isPending || !question.trim()}>
          {ask.isPending ? "Asking…" : "Ask"}
        </Button>
      </form>
      <p className="mt-3 max-w-3xl text-[13px] leading-6 text-neutral-500">
        Try{" "}
        {SUGGESTIONS.map((s, i) => (
          <span key={s}>
            {i > 0 && ", "}
            <button
              type="button"
              onClick={() => submit(s)}
              className="text-neutral-800 underline decoration-neutral-300 underline-offset-2 hover:decoration-neutral-800"
            >
              {s}
            </button>
          </span>
        ))}
      </p>

      <div className="mt-8 space-y-8">
        {ask.error && <ErrorBox error={ask.error} />}
        {a && (
          <>
            <section>
              <Label>Answer</Label>
              <Prose>{a.answer}</Prose>
            </section>
            <section>
              <Label>
                Query
                {a.reasoning && <span className="font-normal text-neutral-400"> · {a.reasoning}</span>}
                {a.attempts > 1 && <span className="font-normal text-neutral-400"> · corrected after one failed attempt</span>}
              </Label>
              <CodeBlock code={a.sql} />
            </section>
            <section>
              <Label>
                Result: {a.rows.length} {a.rows.length === 1 ? "row" : "rows"}
                {a.truncated && " (capped at 200)"}
              </Label>
              <div className="overflow-x-auto">
                <table className={TABLE}>
                  <thead>
                    <tr>
                      {a.columns.map((c) => (
                        <th key={c} className={`${TH} whitespace-nowrap font-mono`}>
                          {c}
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {a.rows.map((r, i) => (
                      <tr key={i}>
                        {r.map((v, j) => (
                          <td key={j} className={`${TD} max-w-xs`}>
                            <Value v={v} />
                          </td>
                        ))}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>
          </>
        )}
      </div>
    </>
  );
}
