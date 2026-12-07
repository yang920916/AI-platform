import { useState } from 'react';
import { Download, Check, XCircle, FileText } from 'lucide-react';
import { Modal } from '@/components/ui/Modal';
import { Button } from '@/components/ui/Button';
import { Field, Textarea } from '@/components/ui/Field';
import { CATEGORY_LABEL } from '@/constants/categories';
import { provider } from '@/lib/provider';
import { downloadBase64 } from '@/lib/download';
import type { TrainingRecord, Attendance } from '@/types';
import { cn } from '@/lib/utils';

interface Props {
  record: TrainingRecord | null;
  onClose: () => void;
  onReviewed: () => void;
}

export function ReviewDetailModal({ record, onClose, onReviewed }: Props) {
  const [attendance, setAttendance] = useState<Attendance>('present');
  const [comment, setComment] = useState('');
  const [busy, setBusy] = useState<'approved' | 'rejected' | null>(null);
  const [downloading, setDownloading] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  if (!record) return null;
  const atts = record.attachments || [];

  const doDownload = async (attId: string, name: string, mime: string) => {
    setDownloading(attId);
    try {
      const b = await provider.getAttachment(attId);
      downloadBase64(b.base64, name, mime || 'application/octet-stream');
    } catch (e: any) { setError(e?.message || '下載失敗'); }
    finally { setDownloading(null); }
  };

  const review = async (decision: 'approved' | 'rejected') => {
    if (decision === 'rejected' && !comment.trim()) { setError('駁回請填寫原因'); return; }
    setBusy(decision); setError(null);
    try {
      await provider.reviewRecord(record.recordId, decision, comment, attendance);
      onReviewed();
      onClose();
      setComment(''); setAttendance('present');
    } catch (e: any) {
      setError(e?.message || '審核失敗');
    } finally {
      setBusy(null);
    }
  };

  return (
    <Modal open={!!record} onClose={onClose} title="審核訓練紀錄" size="lg">
      <div className="space-y-5">
        <div>
          <h4 className="text-lg font-extrabold text-gray-900">{record.title}</h4>
          <p className="text-sm text-gray-500 font-semibold mt-0.5">
            {record.employeeName}（{record.employeeId}） · {CATEGORY_LABEL(record.category)} · {record.trainingDate}
          </p>
        </div>

        <div className="grid grid-cols-3 gap-3 text-center">
          <Stat k="申報時數" v={`${record.totalHours}h`} />
          <Stat k="換算堂數" v={`${(record.totalHours / 3).toFixed(1)} 堂`} />
          <Stat k="附件" v={`${atts.length} 份`} />
        </div>

        {record.description && (
          <div className="bg-gray-50 rounded-xl px-4 py-3">
            <p className="text-[10px] text-gray-400 font-bold mb-1">說明</p>
            <p className="text-sm text-gray-700">{record.description}</p>
          </div>
        )}

        {atts.length > 0 && (
          <div>
            <h5 className="text-sm font-bold text-gray-700 mb-2">佐證附件</h5>
            <ul className="space-y-2">
              {atts.map((a) => (
                <li key={a.attachmentId} className="flex items-center gap-3 bg-gray-50 rounded-xl px-3 py-2">
                  <FileText className="w-4 h-4 text-gray-400 shrink-0" />
                  <span className="text-xs font-bold text-gray-800 truncate flex-1">{a.fileName}</span>
                  <Button size="sm" variant="outline" loading={downloading === a.attachmentId}
                          icon={<Download className="w-3.5 h-3.5" />}
                          onClick={() => doDownload(a.attachmentId, a.fileName, a.mimeType)}>下載</Button>
                </li>
              ))}
            </ul>
          </div>
        )}

        <Field label="出席狀態">
          <div className="flex gap-2">
            {(['present', 'absent'] as Attendance[]).map((a) => (
              <button key={a} onClick={() => setAttendance(a)}
                      className={cn('flex-1 py-2 rounded-xl text-sm font-bold border transition',
                        attendance === a ? 'bg-brand-600 text-white border-brand-600' : 'bg-white text-gray-500 border-gray-200 hover:bg-gray-50')}>
                {a === 'present' ? '實上' : '缺席'}
              </button>
            ))}
          </div>
        </Field>

        <Field label="審核備註（駁回必填）">
          <Textarea rows={2} value={comment} onChange={(e) => setComment(e.target.value)} placeholder="核准附註或駁回原因" />
        </Field>

        {error && <p className="text-xs text-red-600 font-semibold">{error}</p>}

        <div className="flex gap-3 pt-2 border-t border-gray-100">
          <Button variant="danger" className="flex-1" loading={busy === 'rejected'}
                  icon={<XCircle className="w-4 h-4" />} onClick={() => review('rejected')}>駁回</Button>
          <Button variant="brand" className="flex-1" loading={busy === 'approved'}
                  icon={<Check className="w-4 h-4" />} onClick={() => review('approved')}>核准通過</Button>
        </div>
      </div>
    </Modal>
  );
}

function Stat({ k, v }: { k: string; v: string }) {
  return (
    <div className="bg-gray-50 rounded-xl py-3">
      <p className="text-[10px] text-gray-400 font-bold">{k}</p>
      <p className="text-lg font-extrabold text-gray-900">{v}</p>
    </div>
  );
}
