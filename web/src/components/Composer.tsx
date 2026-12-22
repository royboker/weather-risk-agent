import { useEffect, type RefObject } from "react";

export function Composer({ value, onChange, onSubmit, busy, inputRef }: {
  value: string; onChange: (v: string) => void; onSubmit: () => void; busy: boolean;
  inputRef: RefObject<HTMLTextAreaElement | null>;
}) {
  useEffect(() => {  // grow with the text, up to a few lines
    const el = inputRef.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 160)}px`;
    el.style.overflowY = el.scrollHeight > 160 ? "auto" : "hidden";
  }, [value, inputRef]);

  return (
    <form className="fixed inset-x-0 bottom-0 z-20 border-t border-rule bg-surface/95 backdrop-blur-sm"
          onSubmit={(e) => { e.preventDefault(); onSubmit(); }}>
      <div className="mx-auto flex max-w-[1200px] items-end gap-2 px-4 py-3 sm:px-6">
        <label htmlFor="question" className="sr-only">Your question</label>
        <textarea id="question" ref={inputRef} rows={1} maxLength={2000} value={value}
                  onChange={(e) => onChange(e.target.value)}
                  onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); onSubmit(); } }}
                  placeholder="Ask about a US city or region"
                  className="min-h-[44px] flex-1 resize-none rounded-md border border-rule bg-surface px-3 py-2.5 text-[16px] leading-snug placeholder:text-faint focus:border-data focus:outline-none" />
        <button type="submit" disabled={busy || !value.trim()}
                className="h-[44px] shrink-0 rounded-md bg-data px-5 font-medium text-white hover:bg-[#184d72] disabled:cursor-not-allowed disabled:opacity-50">
          {busy ? "Answering…" : "Ask"}
        </button>
      </div>
    </form>
  );
}
