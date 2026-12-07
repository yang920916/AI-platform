import { useCallback, useEffect, useRef, useState } from 'react';
import {
  ChevronLeft, ChevronRight, Download, ExternalLink, FileText, ImageIcon,
  RotateCw, ZoomIn, ZoomOut, AlertCircle,
} from 'lucide-react';
import type { AttachmentMeta } from '@/types';
import { provider } from '@/lib/provider';
import { base64ToBytes, downloadBase64 } from '@/lib/download';
import { isDocx, isImage, isPdf } from '@/lib/fileRules';
import { Spinner } from '@/components/ui/Spinner';
import { Button } from '@/components/ui/Button';
import { cn } from '@/lib/utils';

export interface ViewerGroup {
  key: string;
  label: string;
  attachments: AttachmentMeta[];
}

interface Props {
  groups: ViewerGroup[];
  /** 目前要顯示哪一組（例如審核畫面點到某類別時切換） */
  activeGroup?: string;
  className?: string;
}

type Kind = 'image' | 'pdf';
interface Loaded { url: string; kind: Kind; }

/**
 * 附件內嵌預覽：圖片直接顯示、PDF 以瀏覽器內建檢視器嵌入、Word 先轉 PDF。
 * 不直接使用儲存層網址，改走 getAttachment 的權限檢查後再轉成暫時網址。
 * 點到才載入、已看過的快取、並預先載入下一份。
 */
export function AttachmentViewer({ groups, activeGroup, className }: Props) {
  const nonEmpty = groups.filter((g) => g.attachments.length > 0);
  const [groupKey, setGroupKey] = useState<string | undefined>(activeGroup);
  const [index, setIndex] = useState(0);
  const [state, setState] = useState<{ status: 'idle' | 'loading' | 'ready' | 'error'; loaded?: Loaded; message?: string }>({ status: 'idle' });
  const [rotate, setRotate] = useState(0);
  const [zoom, setZoom] = useState(1);
  const cache = useRef(new Map<string, Loaded>());
  const inflight = useRef(new Map<string, Promise<Loaded>>());

  // 外部指定的組別改變時切換
  useEffect(() => { if (activeGroup) { setGroupKey(activeGroup); setIndex(0); } }, [activeGroup]);

  const group = nonEmpty.find((g) => g.key === groupKey) || nonEmpty[0];
  const files = group?.attachments || [];
  const current = files[Math.min(index, Math.max(files.length - 1, 0))];

  const load = useCallback((att: AttachmentMeta): Promise<Loaded> => {
    const hit = cache.current.get(att.attachmentId);
    if (hit) return Promise.resolve(hit);
    const pending = inflight.current.get(att.attachmentId);
    if (pending) return pending;

    const p = (async (): Promise<Loaded> => {
      let base64: string;
      let mime = att.mimeType || '';
      if (isDocx(att.fileName) || isDocx(mime)) {
        base64 = await provider.convertDocxToPdf(att.attachmentId);
        mime = 'application/pdf';
      } else {
        const b = await provider.getAttachment(att.attachmentId);
        base64 = b.base64;
        mime = b.mimeType || mime;
      }
      const kind: Kind | null =
        isImage(att.fileName) || isImage(mime) ? 'image'
          : isPdf(att.fileName) || isPdf(mime) ? 'pdf' : null;
      if (!kind) throw new Error('此檔案格式無法預覽，請下載後開啟');
      const blobMime = kind === 'pdf' ? 'application/pdf' : (mime.startsWith('image/') ? mime : 'image/png');
      const url = URL.createObjectURL(new Blob([base64ToBytes(base64)], { type: blobMime }));
      const loaded = { url, kind };
      cache.current.set(att.attachmentId, loaded);
      return loaded;
    })();
    inflight.current.set(att.attachmentId, p);
    p.finally(() => inflight.current.delete(att.attachmentId)).catch(() => {});
    return p;
  }, []);

  // 載入目前檔案；完成後預先載入下一份
  useEffect(() => {
    if (!current) { setState({ status: 'idle' }); return; }
    let alive = true;
    setRotate(0); setZoom(1);
    const cached = cache.current.get(current.attachmentId);
    if (cached) setState({ status: 'ready', loaded: cached });
    else setState({ status: 'loading' });

    load(current)
      .then((loaded) => {
        if (!alive) return;
        setState({ status: 'ready', loaded });
        const next = files[files.indexOf(current) + 1];
        if (next) load(next).catch(() => {});
      })
      .catch((e: any) => { if (alive) setState({ status: 'error', message: e?.message || '載入失敗' }); });
    return () => { alive = false; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [current?.attachmentId, load]);

  // 卸載時釋放暫時網址
  useEffect(() => {
    const store = cache.current;
    return () => { store.forEach((v) => URL.revokeObjectURL(v.url)); store.clear(); };
  }, []);

  if (!nonEmpty.length) {
    return (
      <div className={cn('flex flex-col items-center justify-center text-gray-400 bg-gray-50 rounded-2xl border border-dashed border-gray-200 min-h-[240px]', className)}>
        <FileText className="w-8 h-8 mb-2" />
        <p className="text-xs font-semibold">沒有附件可預覽</p>
      </div>
    );
  }

  const go = (delta: number) => setIndex((i) => Math.min(Math.max(i + delta, 0), files.length - 1));
  const pos = files.indexOf(current);

  const download = async () => {
    try {
      const b = await provider.getAttachment(current.attachmentId);
      downloadBase64(b.base64, current.fileName, b.mimeType || 'application/octet-stream');
    } catch { /* 下載失敗不影響預覽 */ }
  };

  return (
    <div
      className={cn('flex flex-col bg-white border border-gray-200 rounded-2xl overflow-hidden outline-none', className)}
      tabIndex={0}
      onKeyDown={(e) => {
        if (e.key === 'ArrowLeft') { e.preventDefault(); go(-1); }
        if (e.key === 'ArrowRight') { e.preventDefault(); go(1); }
      }}
      aria-label="附件預覽"
    >
      {/* 類別分頁 */}
      {nonEmpty.length > 1 && (
        <div className="flex gap-1 p-2 bg-gray-50 border-b border-gray-200 overflow-x-auto">
          {nonEmpty.map((g) => (
            <button
              key={g.key} type="button"
              onClick={() => { setGroupKey(g.key); setIndex(0); }}
              className={cn(
                'px-3 py-1.5 rounded-lg text-xs font-bold whitespace-nowrap transition',
                g.key === group.key ? 'bg-white text-brand-700 shadow-sm' : 'text-gray-500 hover:bg-white/60'
              )}
            >
              {g.label}（{g.attachments.length}）
            </button>
          ))}
        </div>
      )}

      {/* 檔案列 */}
      <div className="flex items-center gap-2 px-3 py-2 border-b border-gray-100">
        <button type="button" onClick={() => go(-1)} disabled={pos <= 0}
                className="p-1.5 rounded-lg text-gray-500 hover:bg-gray-100 disabled:opacity-30" title="上一份（←）">
          <ChevronLeft className="w-4 h-4" />
        </button>
        <div className="min-w-0 flex-1 flex items-center gap-2">
          {isImage(current.fileName) ? <ImageIcon className="w-4 h-4 text-gray-400 shrink-0" /> : <FileText className="w-4 h-4 text-gray-400 shrink-0" />}
          <p className="text-xs font-bold text-gray-800 truncate" title={current.fileName}>{current.fileName}</p>
          <span className="text-[10px] text-gray-400 shrink-0">{pos + 1}/{files.length} · {current.sizeKb} KB</span>
        </div>
        <button type="button" onClick={() => go(1)} disabled={pos >= files.length - 1}
                className="p-1.5 rounded-lg text-gray-500 hover:bg-gray-100 disabled:opacity-30" title="下一份（→）">
          <ChevronRight className="w-4 h-4" />
        </button>
      </div>

      {/* 內容 */}
      <div className="relative flex-1 min-h-[300px] bg-gray-100">
        {state.status === 'loading' && (
          <div className="absolute inset-0 flex flex-col items-center justify-center gap-2 text-gray-400">
            <Spinner className="w-6 h-6 text-brand-500" />
            <p className="text-[11px] font-semibold">載入中…</p>
          </div>
        )}

        {state.status === 'error' && (
          <div className="absolute inset-0 flex flex-col items-center justify-center gap-3 p-6 text-center">
            <AlertCircle className="w-7 h-7 text-amber-500" />
            <p className="text-xs font-semibold text-gray-600">{state.message}</p>
            <Button size="sm" variant="outline" icon={<Download className="w-3.5 h-3.5" />} onClick={download}>下載檔案</Button>
          </div>
        )}

        {state.status === 'ready' && state.loaded?.kind === 'image' && (
          <div className="absolute inset-0 overflow-auto flex items-center justify-center p-3">
            <img
              src={state.loaded.url} alt={current.fileName}
              className="max-w-full max-h-full object-contain transition-transform"
              style={{ transform: `rotate(${rotate}deg) scale(${zoom})` }}
            />
          </div>
        )}

        {state.status === 'ready' && state.loaded?.kind === 'pdf' && (
          <iframe src={state.loaded.url} title={current.fileName} className="absolute inset-0 w-full h-full border-0 bg-white" />
        )}
      </div>

      {/* 工具列 */}
      <div className="flex items-center justify-between gap-2 px-3 py-2 border-t border-gray-100">
        <div className="flex items-center gap-1">
          {state.loaded?.kind === 'image' && state.status === 'ready' && (
            <>
              <button type="button" className="p-1.5 rounded-lg text-gray-500 hover:bg-gray-100" title="縮小"
                      onClick={() => setZoom((z) => Math.max(0.5, +(z - 0.25).toFixed(2)))}><ZoomOut className="w-4 h-4" /></button>
              <button type="button" className="px-1.5 text-[11px] font-bold text-gray-500 hover:bg-gray-100 rounded-lg" title="還原"
                      onClick={() => { setZoom(1); setRotate(0); }}>{Math.round(zoom * 100)}%</button>
              <button type="button" className="p-1.5 rounded-lg text-gray-500 hover:bg-gray-100" title="放大"
                      onClick={() => setZoom((z) => Math.min(4, +(z + 0.25).toFixed(2)))}><ZoomIn className="w-4 h-4" /></button>
              <button type="button" className="p-1.5 rounded-lg text-gray-500 hover:bg-gray-100" title="旋轉"
                      onClick={() => setRotate((r) => (r + 90) % 360)}><RotateCw className="w-4 h-4" /></button>
            </>
          )}
        </div>
        <div className="flex items-center gap-1">
          {state.status === 'ready' && state.loaded && (
            <button type="button" className="inline-flex items-center gap-1 px-2 py-1.5 rounded-lg text-[11px] font-bold text-gray-500 hover:bg-gray-100"
                    onClick={() => window.open(state.loaded!.url, '_blank', 'noopener')}>
              <ExternalLink className="w-3.5 h-3.5" /> 新分頁開啟
            </button>
          )}
          <button type="button" className="inline-flex items-center gap-1 px-2 py-1.5 rounded-lg text-[11px] font-bold text-gray-500 hover:bg-gray-100"
                  onClick={download}>
            <Download className="w-3.5 h-3.5" /> 下載
          </button>
        </div>
      </div>
    </div>
  );
}
