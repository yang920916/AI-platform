import type { DataProvider, AttachmentBlob } from './types';
import type { ImportRecordRow, ImportBatchMeta } from '@/types';
import type { MisRecordInput } from '@/lib/misSync';
import { apiGet, apiPost, apiUpload, apiGetBlob, ApiError } from '@/lib/apiClient';
import { setSession, clearSession, updateProfile } from '@/lib/session';
import { bytesToBase64 } from '@/lib/download';
import { validateFile } from '@/lib/fileRules';

export const apiProvider: DataProvider = {
  mode: 'api',
  async getMe() {
    try { const profile = await apiGet<any>('/api/me'); setSession({ profile }); return profile; }
    catch (e) { if (e instanceof ApiError && e.status === 401) { clearSession(); return null; } throw e; }
  },
  getLoginUrl: () => '/login',
  logout() { clearSession(); window.location.href = '/logout'; },
  async getProfile() { const profile = await apiGet<any>('/api/profile'); updateProfile(profile); return profile; },
  async resetPassword() { throw new Error('密碼由中央 IAM 管理，請至 IAM 後台重設'); },
  getSettings: () => apiGet('/api/settings'),
  listMyRecords: () => apiGet('/api/records/mine'),
  submitSubmission: (input) => apiPost('/api/submissions', input),
  async uploadAttachment(target, file) {
    const v = validateFile(file); if (!v.ok) throw new Error(v.error);
    const form = new FormData(); form.append('file', file);
    return apiUpload(`/api/submissions/${encodeURIComponent(target.submissionId)}/attachments/${encodeURIComponent(target.category)}`, form);
  },
  async getAttachment(attachmentId): Promise<AttachmentBlob> {
    const { blob, fileName, mimeType } = await apiGetBlob(`/api/attachments/${encodeURIComponent(attachmentId)}`);
    return { fileName: fileName || attachmentId, mimeType, base64: bytesToBase64(new Uint8Array(await blob.arrayBuffer())) };
  },
  async convertDocxToPdf() { throw new Error('正式站不支援瀏覽器轉換 Word；Word 原檔仍可下載審閱'); },
  async uploadMergedPdf(recordId) {
    const r = await apiPost<{ mergedPdfUrl: string }>(`/api/records/${encodeURIComponent(recordId)}/merge`);
    return { mergedPdfId: recordId, url: r.mergedPdfUrl };
  },
  listEmployees: () => apiGet('/api/employees'),
  syncEmployeesFromIam: () => apiPost('/api/employees/sync-iam'),
  upsertEmployee: (profile) => apiPost('/api/employees', profile),
  batchUpsertEmployees: (profiles) => apiPost('/api/employees/batch', { profiles }),
  listPendingRecords: () => apiGet('/api/records/pending'),
  getSubmission: (key) => apiGet(`/api/submissions/${encodeURIComponent(key)}`),
  reviewRecords: (decisions) => apiPost('/api/records/review-batch', { decisions }),
  listReviewLogs: () => apiGet('/api/review-logs'),
  listAllRecords(year, status) {
    const q = new URLSearchParams(); if (year) q.set('year', String(year)); if (status) q.set('status', status);
    return apiGet(`/api/records?${q.toString()}`);
  },
  batchImportRecords(rows: ImportRecordRow[], batchId?: string, meta?: ImportBatchMeta) {
    return apiPost('/api/records/import', { rows, batchId, meta });
  },
  listImportBatches: () => apiGet('/api/import-batches'),
  undoImportBatch: (batchId: string) => apiPost(`/api/import-batches/${encodeURIComponent(batchId)}/undo`),
  syncMisRecords(rows: MisRecordInput[]) { return apiPost('/api/mis/sync', { rows }); },
  listMisSyncRuns: () => apiGet('/api/mis/runs'),
  enqueueMails: (input) => apiPost('/api/mail/enqueue', input),
  listMailBatches: () => apiGet('/api/mail/batches'),
  listMailQueue: (batchId) => apiGet(`/api/mail/queue/${encodeURIComponent(batchId)}`),
  requeueFailedMails: (batchId) => apiPost(`/api/mail/requeue/${encodeURIComponent(batchId)}`),
  cancelMailBatch: (batchId) => apiPost(`/api/mail/cancel/${encodeURIComponent(batchId)}`),
  getMailStatus: () => apiGet('/api/mail/status'),
  listNotifications: () => apiGet('/api/notifications'),
  async markNotificationsRead(ids) { await apiPost('/api/notifications/read', { ids }); },
};
