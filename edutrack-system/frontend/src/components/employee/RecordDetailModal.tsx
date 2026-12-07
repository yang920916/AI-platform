import { useState } from 'react';
import { Download, Eye, FileStack, FolderOpen, Paperclip, FileText, ImageIcon } from 'lucide-react';
import { Modal } from '@/components/ui/Modal';
import { Button } from '@/components/ui/Button';
import { StatusBadge } from '@/components/ui/Badge';
import { AttachmentViewer } from '@/components/ui/AttachmentViewer';
import { CATEGORY_LABEL } from '@/constants/categories';
import { provider } from '@/lib/provider';
import { mergeToPdf, type MergeItem } from '@/lib/pdfMerge';
import { downloadBase64, downloadBytes, bytesToBase64 } from '@/lib/download';
import { isImage, isDocx } from '@/lib/fileRules';
import type { Profile, TrainingRecord } from '@/types';

interface Props {
  record: TrainingRecord | null;
  /** 同一申報單、同類別的所有明細（含本筆）；多筆時附件為共用，彙總封面會列出全部 */
  siblings?: TrainingRecord[];
  profile: Profile;
  onClose: () => void;
  onChanged?: () => void;
}

const statusLabelOf = (s: TrainingRecord['status']) =>
  s === 'approved' ? '已核准' : s === 'partial' ? '部分核准' : s === 'rejected' ? '已駁回' : '待審核';

export function RecordDetailModal({ record, siblings, profile, onClose, onChanged }: Props) {
  const [downloading, setDownloading] = useState<string | null>(null);
  const [merging, setMerging] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const [showPreview, setShowPreview] = useState(false);

  if (!record) return null;
  const atts = record.attachments || [];
  const group = siblings && siblings.length > 1 ? siblings : null;
  const groupHours = group ? Math.round(group.reduce((s, r) => s + r.totalHours, 0) * 100) / 100 : record.totalHours;

  const downloadOne = async (attachmentId: string, fileName: string, mimeType: string) => {
    setDownloading(attachmentId); setMsg(null);
    try {
      const blob = await provider.getAttachment(attachmentId);
      downloadBase64(blob.base64, fileName, mimeType || 'application/octet-stream');
    } catch (e: any) {
      setMsg(e?.message || '下載失敗');
    } finally {
      setDownloading(null);
    }
  };

  const mergeAll = async () => {
    if (!atts.length) { setMsg('此紀錄尚無附件可彙總'); return; }
    setMerging(true); setMsg(null);
    try {
      const items: MergeItem[] = [];
      for (const a of atts) {
        const blob = await provider.getAttachment(a.attachmentId);
        if (isDocx(a.fileName) || isDocx(a.mimeType)) {
          try {
            const pdfB64 = await provider.convertDocxToPdf(a.attachmentId);
            items.push({ fileName: a.fileName.replace(/\.docx?$/i, '.pdf'), mimeType: 'application/pdf', base64: pdfB64 });
          } catch (e: any) {
            setMsg(`「${a.fileName}」轉檔略過：${e?.message || ''}`);
          }
        } else {
          items.push({ fileName: a.fileName, mimeType: blob.mimeType, base64: blob.base64 });
        }
      }
      const bytes = await mergeToPdf(items, {
        employeeId: record.employeeId,
        name: record.employeeName || profile.name,
        dept: profile.dept,
        position: profile.position,
        title: record.title,
        category: CATEGORY_LABEL(record.category),
        trainingDate: record.trainingDate,
        totalHours: groupHours,
        statusLabel: statusLabelOf(record.status),
        attachmentNames: atts.map((a) => a.fileName),
        lines: group?.map((r) => ({
          title: r.title, trainingDate: r.trainingDate, totalHours: r.totalHours, statusLabel: statusLabelOf(r.status),
        })),
      });
      const fileName = `彙總_${record.employeeId}_${record.trainingMonth}_${record.title}.pdf`.replace(/[\\/:*?"<>|]/g, '');
      downloadBytes(bytes, fileName, 'application/pdf');

      // 回存後端；離線展示模式只模擬這個動作。
      try {
        await provider.uploadMergedPdf(record.recordId, bytesToBase64(bytes));
        onChanged?.();
        setMsg(provider.mode === 'api' ? '已下載，並回存至系統附件資料夾。' : '已下載彙總 PDF。');
      } catch {
        setMsg('已下載彙總 PDF（回存後端失敗）。');
      }
    } catch (e: any) {
      setMsg(e?.message || '彙總失敗');
    } finally {
      setMerging(false);
    }
  };

  return (
    <Modal open={!!record} onClose={onClose} title="訓練紀錄明細" size="lg">
      <div className="space-y-5">
        <div className="flex items-start justify-between gap-3">
          <div>
            <h4 className="text-lg font-extrabold text-gray-900">{record.title}</h4>
            <p className="text-sm text-gray-500 font-semibold mt-0.5">
              {CATEGORY_LABEL(record.category)} · {record.trainingDate}
            </p>
          </div>
          <StatusBadge status={record.status} />
        </div>

        <div className="grid grid-cols-3 gap-3 text-center">
          <div className="bg-gray-50 rounded-xl py-3">
            <p className="text-[10px] text-gray-400 font-bold">合計時數</p>
            <p className="text-lg font-extrabold text-gray-900">{record.totalHours}h</p>
          </div>
          {record.source === 'user' ? (
            <div className="bg-gray-50 rounded-xl py-3">
              <p className="text-[10px] text-gray-400 font-bold">核定時數</p>
              <p className="text-lg font-extrabold text-gray-900">
                {record.status === 'pending' ? '待審核' : `${record.approvedHours ?? 0}h`}
              </p>
            </div>
          ) : (
            <div className="bg-gray-50 rounded-xl py-3">
              <p className="text-[10px] text-gray-400 font-bold">出席狀態</p>
              <p className="text-lg font-extrabold text-gray-900">{record.attendance === 'absent' ? '缺席' : '實上'}</p>
            </div>
          )}
          <div className="bg-gray-50 rounded-xl py-3">
            <p className="text-[10px] text-gray-400 font-bold">附件</p>
            <p className="text-lg font-extrabold text-gray-900">{atts.length} 份</p>
          </div>
        </div>

        {record.description && (
          <div className="bg-gray-50 rounded-xl px-4 py-3">
            <p className="text-[10px] text-gray-400 font-bold mb-1">說明</p>
            <p className="text-sm text-gray-700">{record.description}</p>
          </div>
        )}

        {record.reviewerName && (
          <div className="text-xs text-gray-500 font-semibold">
            審核：{record.reviewerName}（{record.reviewerId}） · {record.reviewedAt?.slice(0, 10)}
            {record.reviewComment && (
              <span className="block text-gray-400 mt-0.5">
                {record.status === 'approved' ? '備註' : '原因'}：{record.reviewComment}
              </span>
            )}
          </div>
        )}

        <div>
          <div className="flex items-center justify-between mb-2">
            <h5 className="text-sm font-bold text-gray-700 flex items-center gap-1.5">
              <Paperclip className="w-4 h-4 text-gray-400" /> 佐證附件
              {group && (
                <span className="text-[10px] text-gray-400 font-semibold">
                  （同一申報單的「{CATEGORY_LABEL(record.category)}」共 {group.length} 筆共用）
                </span>
              )}
            </h5>
            {record.folderUrl && (
              <a href={record.folderUrl} target="_blank" rel="noreferrer"
                 className="text-[11px] text-brand-600 font-bold hover:underline inline-flex items-center gap-1">
                <FolderOpen className="w-3.5 h-3.5" /> 附件資料夾
              </a>
            )}
          </div>

          {atts.length === 0 ? (
            <p className="text-xs text-gray-400 py-4 text-center">尚無附件</p>
          ) : (
            <ul className="space-y-2">
              {atts.map((a) => (
                <li key={a.attachmentId} className="flex items-center gap-3 bg-gray-50 rounded-xl px-3 py-2">
                  <div className="w-8 h-8 rounded-lg bg-white border border-gray-200 flex items-center justify-center shrink-0">
                    {isImage(a.fileName) ? <ImageIcon className="w-4 h-4 text-gray-400" /> : <FileText className="w-4 h-4 text-gray-400" />}
                  </div>
                  <div className="min-w-0 flex-1">
                    <p className="text-xs font-bold text-gray-800 truncate">{a.fileName}</p>
                    <p className="text-[10px] text-gray-400">{a.sizeKb} KB</p>
                  </div>
                  <Button size="sm" variant="outline" loading={downloading === a.attachmentId}
                          icon={<Download className="w-3.5 h-3.5" />}
                          onClick={() => downloadOne(a.attachmentId, a.fileName, a.mimeType)}>
                    下載
                  </Button>
                </li>
              ))}
            </ul>
          )}
        </div>

        {atts.length > 0 && (
          <div>
            <Button size="sm" variant="outline" icon={<Eye className="w-4 h-4" />} onClick={() => setShowPreview((v) => !v)}>
              {showPreview ? '收合預覽' : '預覽附件'}
            </Button>
            {showPreview && (
              <AttachmentViewer
                className="mt-3 h-[50vh] min-h-[320px]"
                groups={[{ key: 'all', label: CATEGORY_LABEL(record.category), attachments: atts }]}
              />
            )}
          </div>
        )}

        <div className="flex items-center justify-between gap-3 pt-2 border-t border-gray-100">
          <p className="text-[11px] text-gray-400">
            彙總會加上封面頁{group ? `（列出本類別 ${group.length} 筆）` : ''}，並依序合併所有附件為單一 PDF。
          </p>
          <Button variant="brand" loading={merging} disabled={!atts.length}
                  icon={<FileStack className="w-4 h-4" />} onClick={mergeAll}>
            彙總成一份 PDF
          </Button>
        </div>

        {msg && <p className="text-xs text-brand-700 font-semibold bg-brand-50 rounded-lg px-3 py-2">{msg}</p>}
      </div>
    </Modal>
  );
}
