import { useRef, useState } from 'react';
import { UploadCloud, FileText, X, AlertCircle, CheckCircle2 } from 'lucide-react';
import { validateFile, isImage } from '@/lib/fileRules';
import { ALLOWED_EXTENSIONS, MAX_FILE_MB, MAX_FILES_PER_ZONE } from '@/config';
import { cn } from '@/lib/utils';

interface Props {
  files: File[];
  onChange: (files: File[]) => void;
  disabled?: boolean;
  /** 上傳區標題（預設「點擊或拖曳上傳佐證附件」） */
  title?: string;
  /** 該類別要附什麼證明的提示文字 */
  hint?: string;
  /** 已上傳到後端的檔案：顯示「已上傳」並不可移除（後端沒有刪除附件的動作） */
  lockedFiles?: ReadonlySet<File>;
  /** 三欄附件總繳交區使用較緊湊的版型 */
  compact?: boolean;
}

export function FilePicker({ files, onChange, disabled, title, hint, lockedFiles, compact }: Props) {
  const inputRef = useRef<HTMLInputElement>(null);
  const [error, setError] = useState<string | null>(null);
  const [dragOver, setDragOver] = useState(false);

  const addFiles = (incoming: FileList | File[]) => {
    setError(null);
    const list = Array.from(incoming);
    const next = [...files];
    for (const f of list) {
      if (next.length >= MAX_FILES_PER_ZONE) { setError(`此上傳區最多 ${MAX_FILES_PER_ZONE} 份附件`); break; }
      const v = validateFile(f);
      if (!v.ok) { setError(v.error!); continue; }
      if (next.some((e) => e.name === f.name && e.size === f.size)) continue;
      next.push(f);
    }
    onChange(next);
  };

  const remove = (idx: number) => onChange(files.filter((_, i) => i !== idx));

  return (
    <div>
      <div
        onClick={() => !disabled && inputRef.current?.click()}
        onDragOver={(e) => { e.preventDefault(); setDragOver(true); }}
        onDragLeave={() => setDragOver(false)}
        onDrop={(e) => { e.preventDefault(); setDragOver(false); if (!disabled) addFiles(e.dataTransfer.files); }}
        className={cn(
          'border-2 border-dashed rounded-2xl text-center cursor-pointer transition',
          compact ? 'p-3 min-h-36 flex flex-col items-center justify-center' : 'p-5',
          dragOver ? 'border-brand-400 bg-brand-50' : 'border-gray-200 hover:border-brand-300 hover:bg-gray-50',
          disabled && 'opacity-50 cursor-not-allowed'
        )}
      >
        <UploadCloud className="w-7 h-7 mx-auto text-brand-400 mb-1.5" />
        <p className="text-sm font-bold text-gray-700">{title || '點擊或拖曳上傳佐證附件'}</p>
        {hint && <p className="text-[11px] text-gray-500 mt-1 font-semibold">{hint}</p>}
        <p className="text-[11px] text-gray-400 mt-1">
          支援 {ALLOWED_EXTENSIONS.join(' / ')}，單檔 ≤ {MAX_FILE_MB}MB，最多 {MAX_FILES_PER_ZONE} 份
        </p>
        <input
          ref={inputRef} type="file" multiple hidden disabled={disabled}
          accept=".pdf,.doc,.docx,.png,.jpg,.jpeg"
          data-testid="file-input"
          onChange={(e) => { if (e.target.files) addFiles(e.target.files); e.target.value = ''; }}
        />
      </div>

      {error && (
        <div className="flex items-center gap-2 text-xs text-red-600 mt-2 font-semibold">
          <AlertCircle className="w-4 h-4 shrink-0" /> {error}
        </div>
      )}

      {files.length > 0 && (
        <ul className="mt-3 space-y-2">
          {files.map((f, i) => {
            const locked = lockedFiles?.has(f);
            return (
              <li key={`${f.name}-${i}`} className="flex items-center gap-3 bg-gray-50 rounded-xl px-3 py-2">
                <div className="w-9 h-9 rounded-lg bg-white border border-gray-200 flex items-center justify-center shrink-0 overflow-hidden">
                  {isImage(f.name)
                    ? <img src={URL.createObjectURL(f)} alt="" className="w-full h-full object-cover" />
                    : <FileText className="w-4 h-4 text-gray-400" />}
                </div>
                <div className="min-w-0 flex-1">
                  <p className="text-xs font-bold text-gray-800 truncate">{f.name}</p>
                  <p className="text-[10px] text-gray-400">{(f.size / 1024).toFixed(0)} KB</p>
                </div>
                {locked ? (
                  <span className="inline-flex items-center gap-1 text-[10px] font-bold text-emerald-600">
                    <CheckCircle2 className="w-3.5 h-3.5" /> 已上傳
                  </span>
                ) : (
                  <button type="button" onClick={() => remove(i)} disabled={disabled}
                          className="p-1 text-gray-400 hover:text-red-600 hover:bg-red-50 rounded-lg disabled:opacity-40">
                    <X className="w-4 h-4" />
                  </button>
                )}
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}
