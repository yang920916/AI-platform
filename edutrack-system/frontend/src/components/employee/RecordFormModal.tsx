import { useMemo, useState } from 'react';
import { Sparkles } from 'lucide-react';
import { Modal } from '@/components/ui/Modal';
import { Button } from '@/components/ui/Button';
import { Field, Input, Select, Textarea } from '@/components/ui/Field';
import { FilePicker } from './FilePicker';
import { CATEGORIES, CATEGORY_MAP } from '@/constants/categories';
import { timeToHours, coursesFromHours } from '@/lib/calc';
import { provider } from '@/lib/provider';
import type { CategoryKey } from '@/types';

interface Props { open: boolean; onClose: () => void; onDone: () => void; }

const todayStr = () => new Date().toISOString().slice(0, 10);

export function RecordFormModal({ open, onClose, onDone }: Props) {
  const [title, setTitle] = useState('');
  const [category, setCategory] = useState<CategoryKey>('internal');
  const [hours, setHours] = useState('0');
  const [minutes, setMinutes] = useState('0');
  const [date, setDate] = useState(todayStr());
  const [description, setDescription] = useState('');
  const [files, setFiles] = useState<File[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [progress, setProgress] = useState<{ done: number; total: number } | null>(null);

  const total = useMemo(() => timeToHours(Number(hours), Number(minutes)), [hours, minutes]);
  const isMinuteBased = CATEGORY_MAP[category]?.minuteBased;

  const reset = () => {
    setTitle(''); setCategory('internal'); setHours('0'); setMinutes('0');
    setDate(todayStr()); setDescription(''); setFiles([]); setError(null); setProgress(null);
  };

  const submit = async () => {
    if (!title.trim()) { setError('請輸入訓練活動名稱'); return; }
    if (total <= 0) { setError('時數需大於 0（時或分至少填一項）'); return; }
    setBusy(true); setError(null);
    try {
      const rec = await provider.submitRecord({
        title, category, hours: Number(hours), minutes: Number(minutes),
        trainingDate: date, description,
      });
      const failed: string[] = [];
      if (files.length) {
        setProgress({ done: 0, total: files.length });
        for (let i = 0; i < files.length; i++) {
          try {
            await provider.uploadAttachment(rec.recordId, files[i]);
          } catch { failed.push(files[i].name); }
          setProgress({ done: i + 1, total: files.length });
        }
      }
      if (failed.length) {
        setError(`紀錄已送出，但 ${failed.length} 份附件上傳失敗：${failed.join('、')}`);
        setBusy(false);
        onDone();
        return;
      }
      reset();
      onDone();
      onClose();
    } catch (e: any) {
      setError(e?.message || '送出失敗');
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal
      open={open}
      onClose={busy ? () => {} : onClose}
      title="新增訓練時數"
      size="lg"
      footer={
        <>
          <Button variant="ghost" onClick={onClose} disabled={busy}>取消</Button>
          <Button variant="primary" onClick={submit} loading={busy}>
            {progress ? `上傳附件 ${progress.done}/${progress.total}` : '送出申請'}
          </Button>
        </>
      }
    >
      <div className="space-y-4">
        <Field label="訓練活動名稱">
          <Input value={title} onChange={(e) => setTitle(e.target.value)} placeholder="例如：ISO 9001 內部稽核員訓練" />
        </Field>

        <Field label="訓練類別">
          <Select value={category} onChange={(e) => setCategory(e.target.value as CategoryKey)}>
            {CATEGORIES.map((c) => <option key={c.key} value={c.key}>{c.label}</option>)}
          </Select>
        </Field>

        <div className="grid grid-cols-2 gap-4">
          <Field label="時數（小時）">
            <Input type="number" min={0} step={1} value={hours} onChange={(e) => setHours(e.target.value)} />
          </Field>
          <Field label="分鐘數">
            <Select value={minutes} onChange={(e) => setMinutes(e.target.value)}>
              {[0, 15, 30, 45].map((m) => <option key={m} value={m}>{m} 分</option>)}
            </Select>
          </Field>
        </div>

        <div className="flex items-center justify-between bg-brand-50 rounded-xl px-4 py-2.5 text-sm">
          <span className="text-brand-700 font-semibold">合計時數換算</span>
          <span className="font-extrabold text-brand-700">
            {total} 小時 ≈ {coursesFromHours(total)} 堂
          </span>
        </div>

        {isMinuteBased && (
          <p className="flex items-center gap-1.5 text-[11px] text-amber-700 bg-amber-50 rounded-lg px-3 py-2 font-semibold">
            <Sparkles className="w-3.5 h-3.5" /> 網大時數以「分鐘」累計；建議於次月 5 日前登錄，遇假日自動轉次月列計。
          </p>
        )}

        <Field label="訓練日期">
          <Input type="date" value={date} onChange={(e) => setDate(e.target.value)} />
        </Field>

        <Field label="說明（選填）">
          <Textarea rows={2} value={description} onChange={(e) => setDescription(e.target.value)} placeholder="課程內容摘要、心得或備註" />
        </Field>

        <Field label="佐證附件">
          <FilePicker files={files} onChange={setFiles} disabled={busy} />
        </Field>

        {error && <p className="text-xs text-red-600 font-semibold">{error}</p>}
      </div>
    </Modal>
  );
}
