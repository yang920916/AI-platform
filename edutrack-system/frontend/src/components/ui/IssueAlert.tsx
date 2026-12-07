import { useEffect, useRef } from 'react';
import { AlertCircle } from 'lucide-react';

export interface Issue {
  text: string;
  /** 有問題的那一筆所在元素的 id；點擊該項會捲動過去 */
  targetId?: string;
}

interface Props {
  issues: Issue[];
  title?: string;
}

/**
 * 表單錯誤清單：放在對話框內容的最上方並固定（sticky），捲動到下面時也看得到；
 * 出現時自動捲到可見處，點擊某一項會捲動到有問題的那一筆。
 */
export function IssueAlert({ issues, title = '尚未送出，請修正以下項目' }: Props) {
  const ref = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (issues.length) ref.current?.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
  }, [issues]);

  if (!issues.length) return null;

  const go = (id?: string) => {
    if (!id) return;
    document.getElementById(id)?.scrollIntoView({ block: 'center', behavior: 'smooth' });
  };

  return (
    <div
      ref={ref} role="alert" data-testid="issue-alert"
      className="sticky top-0 z-20 bg-red-50 border border-red-200 rounded-xl px-4 py-3 shadow-md"
    >
      <p className="flex items-center gap-1.5 text-sm font-bold text-red-700 mb-1">
        <AlertCircle className="w-4 h-4" /> {title}
      </p>
      <ul className="list-disc pl-5 space-y-1 text-sm text-red-600 font-semibold">
        {issues.map((it, i) => (
          <li key={i}>
            {it.targetId ? (
              <button type="button" onClick={() => go(it.targetId)} className="text-left underline decoration-red-300 underline-offset-2 hover:text-red-800">
                {it.text}
              </button>
            ) : it.text}
          </li>
        ))}
      </ul>
    </div>
  );
}
