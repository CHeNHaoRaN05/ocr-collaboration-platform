/** PDF 阅读、翻页与缩放。 */
import { useEffect, useRef, useState } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";
import * as pdfjs from "pdfjs-dist";
import workerUrl from "pdfjs-dist/build/pdf.worker.min.mjs?url";
import { useAuth } from "../../app/AuthProvider";
import { api, apiBlob, tokenStore } from "../../shared/http";
import type { FileItem } from "../../shared/types";
import { fileBlob } from "../files/filesApi";
import { useResource } from "../management/useResource";
import { filePermissions, type FilePermissions } from "./readerApi";
import { latestJobOf } from "../ocr/ocrApi";
import OcrPanel from "../ocr/OcrPanel";
import ReaderNotes from "./ReaderNotes";

pdfjs.GlobalWorkerOptions.workerSrc = workerUrl;

export default function ReaderPage() {
  const { fileId = "" } = useParams();
  const { me, can } = useAuth();
  if (!can("view") || !/^[\w-]+$/.test(fileId))
    return <p role="alert">文档不存在或无权查看。</p>;
  return <ReaderAccess key={`${me?.id}:${fileId}`} fileId={fileId} />;
}

function ReaderAccess({ fileId }: { fileId: string }) {
  const access = useResource(async (signal) => {
    const rights = await filePermissions(fileId, signal);
    if (!rights.permissions.includes("view")) throw new Error("文档不存在或无权查看。");
    const file = await api<FileItem>(`/files/${fileId}`, { signal });
    return { rights, file };
  }, [fileId]);
  const { data, reload } = access;
  // 已打开的页面也要响应撤销和到期。权限未变时保留阅读位置和未提交的批注。
  useEffect(() => {
    if (!data) return;
    const controller = new AbortController();
    let pending = false;
    async function check() {
      if (document.hidden || pending) return;
      pending = true;
      try {
        const next = await filePermissions(fileId, controller.signal);
        if (JSON.stringify(next) !== JSON.stringify(data?.rights)) reload();
      } catch {
        if (!controller.signal.aborted) reload();
      } finally {
        pending = false;
      }
    }
    const timer = window.setInterval(check, 30000);
    window.addEventListener("focus", check);
    document.addEventListener("visibilitychange", check);
    return () => {
      controller.abort();
      window.clearInterval(timer);
      window.removeEventListener("focus", check);
      document.removeEventListener("visibilitychange", check);
    };
  }, [data, fileId, reload]);
  if (access.error) return <div className="card">
    <p role="alert" className="error">{access.error}</p>
    <button onClick={reload}>重新加载</button>
    <Link to="/collaboration">返回文件协作</Link>
  </div>;
  if (!data) return <p role="status">正在加载文档…</p>;
  return <Reader {...data} />;
}

function Reader({ file, rights }: { file: FileItem; rights: FilePermissions }) {
  const fileId = file.id;
  const { can } = useAuth();
  const allowed = (action: string) => can(action) && rights.permissions.includes(action);
  const canDownload = allowed("download");
  const canOcr = allowed("ocr");
  const renderPdf = canDownload && file.media_type === "application/pdf";
  const [params, setParams] = useSearchParams();
  const maxPage = file.page_count || 1;
  function clamp(page: number) {
    return Number.isInteger(page) ? Math.min(Math.max(1, page), maxPage) : 1;
  }
  const pageNo = clamp(Number(params.get("page") ?? 1));
  const [scale, setScale] = useState(1);
  const [jobId, setJobId] = useState<string | null>(null);
  const [imageUrl, setImageUrl] = useState<string | null>(null);
  const [imageError, setImageError] = useState("");
  const canvasRef = useRef<HTMLCanvasElement>(null);

  useEffect(() => {
    let active = true;
    void latestJobOf(fileId).then((result) => {
      if (active) setJobId((current) => current ?? result.job_id);
    }).catch(() => undefined);
    return () => { active = false; };
  }, [fileId]);

  useEffect(() => {
    if (!renderPdf) return;
    let cancelled = false;
    setImageError("");
    const task = pdfjs.getDocument({
      url: `/api/v1/files/${fileId}/content`,
      httpHeaders: { Authorization: `Bearer ${tokenStore.get()}` },
    });
    (async () => {
      const doc = await task.promise;
      if (cancelled) return;
      const page = await doc.getPage(pageNo);
      const viewport = page.getViewport({ scale });
      const canvas = canvasRef.current;
      if (cancelled || !canvas) return;
      canvas.width = Math.floor(viewport.width);
      canvas.height = Math.floor(viewport.height);
      await page.render({ canvasContext: canvas.getContext("2d")!, viewport }).promise;
    })().catch(() => {
      if (!cancelled) setImageError("PDF 加载失败，请刷新页面并检查文档权限。");
    });
    return () => {
      cancelled = true;
      void task.destroy();
    };
  }, [renderPdf, fileId, pageNo, scale]);

  useEffect(() => {
    if (renderPdf) return;
    const controller = new AbortController();
    let objectUrl: string | null = null;
    setImageUrl(null);
    setImageError("");
    // 未获下载权限时，PDF 和图片一律取服务端重绘的页图，无原件回退。
    const request = canDownload
      ? fileBlob(fileId, controller.signal)
      : apiBlob(`/acl/files/${fileId}/pages/${pageNo}`, undefined, controller.signal);
    void request
      .then((blob) => {
        if (controller.signal.aborted) return;
        objectUrl = URL.createObjectURL(blob);
        setImageUrl(objectUrl);
      })
      .catch((error) => {
        if (!controller.signal.aborted)
          setImageError(error instanceof Error ? error.message : "图片加载失败");
      });
    return () => {
      controller.abort();
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [renderPdf, canDownload, fileId, pageNo]);

  function goto(next: number) {
    setParams({ page: String(clamp(next)) });
  }

  return (
    <div className="row" style={{ alignItems: "flex-start" }}>
      <div className="card" style={{ flex: "2 1 480px", minWidth: 0 }}>
        <div className="row">
          <button disabled={pageNo <= 1} onClick={() => goto(pageNo - 1)}>上一页</button>
          <span>{pageNo} / {maxPage}</span>
          <button disabled={pageNo >= maxPage} onClick={() => goto(pageNo + 1)}>下一页</button>
          <form onSubmit={(event) => {
            event.preventDefault();
            goto(Number(new FormData(event.currentTarget).get("page")));
          }}>
            <input key={pageNo} name="page" type="number" aria-label="跳转页码"
              defaultValue={pageNo} min={1} max={maxPage} required style={{ width: "5em" }} />
            <button type="submit">跳转</button>
          </form>
          <button aria-label="缩小显示" onClick={() => setScale((s) => Math.max(0.5, Number((s - 0.1).toFixed(1))))}>-</button>
          <span className="muted">{Math.round(scale * 100)}%</span>
          <button aria-label="放大显示" onClick={() => setScale((s) => Math.min(3, Number((s + 0.1).toFixed(1))))}>+</button>
          <strong style={{ overflowWrap: "anywhere" }}>{file.name}</strong>
          {rights.can_manage && allowed("share") &&
            <Link to={`/collaboration?file=${fileId}`}>管理协作者</Link>}
        </div>
        {!canDownload && <p className="muted">仅提供逐页预览，未开放原件下载。</p>}
        <div className="page-canvas-wrap" style={{ marginTop: 12, width: "100%", overflow: "auto" }}>
          {renderPdf && <canvas key={`${pageNo}:${scale}`} ref={canvasRef} />}
          {!renderPdf && imageUrl && (
            <img
              className="reader-image"
              src={imageUrl}
              alt={`${file.name} 第 ${pageNo} 页`}
              style={{ width: `${Math.round(scale * 100)}%` }}
            />
          )}
          {!renderPdf && !imageUrl && !imageError && (
            <p className="muted">正在加载图片…</p>
          )}
          {imageError && <p className="error" role="alert">{imageError}</p>}
        </div>
      </div>
      <div style={{ flex: "1 1 280px", minWidth: 0 }}>
        <OcrPanel jobId={jobId} onJobChange={setJobId} canOcr={canOcr}
          canDownload={canDownload} canSettle={rights.can_settle} />
        <ReaderNotes canEdit={allowed("edit")} fileId={fileId} pageNo={pageNo} onPageChange={goto} />
      </div>
    </div>
  );
}
