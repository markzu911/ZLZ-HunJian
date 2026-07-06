import { useState, useEffect, useRef, useCallback } from "react";
import { toast } from "react-toastify";
import electronService from "../../services/electronService";
import ExternalWebpage from "../../components/ExternalWebpage";
import Textarea from "../../components/Textarea";
import Tabs from "../../components/Tabs";
import DownloadControls from "../../components/DownloadControls";
import DownloadButton from "../../components/DownloadButton";
import LogModule from "../../components/LogModule";
import { applyLogBatch } from "../../utils/downloadLog";

import "./index.less";

const API_BASE_URL = "http://127.0.0.1:30000/openapi/capcut-mate/v1";
const AI_HISTORY_KEY = "capcutMate.aiMixHistory";

const isBrowserMode = () => !window.electronAPI;

const appendBrowserHistory = (record) => {
  const oldRecords = JSON.parse(localStorage.getItem(AI_HISTORY_KEY) || "[]");
  const nextRecords = [
    record,
    ...oldRecords.filter((item) => item.draft_id !== record.draft_id),
  ].slice(0, 100);
  localStorage.setItem(AI_HISTORY_KEY, JSON.stringify(nextRecords));
};

function MainPage() {
  const [textareaValue, setTextareaValue] = useState(
    () => localStorage.getItem("capcutMate.latestDraftUrl") || ""
  );
  const [isDownloadOpen, setIsDownloadOpen] = useState(true);
  const [logs, setLogs] = useState([]);
  const [isLoading, setIsLoading] = useState(false);

  const downloadPageRef = useRef(null);
  const pendingLogsRef = useRef([]);
  const flushScheduledRef = useRef(false);

  const flushLogQueue = useCallback(() => {
    flushScheduledRef.current = false;
    if (pendingLogsRef.current.length === 0) return;

    const batch = pendingLogsRef.current.splice(0);
    setLogs((prevLogs) => applyLogBatch(prevLogs, batch));
    if (pendingLogsRef.current.length > 0) {
      flushScheduledRef.current = true;
      queueMicrotask(flushLogQueue);
    }
  }, []);

  const enqueueLogEntry = useCallback(
    (logEntry) => {
      pendingLogsRef.current.push(logEntry);
      if (!flushScheduledRef.current) {
        flushScheduledRef.current = true;
        queueMicrotask(flushLogQueue);
      }
    },
    [flushLogQueue]
  );

  useEffect(() => {
    electronService.onFileOperationLog((logEntry) => {
      enqueueLogEntry(logEntry);
    });

    return () => {
      try {
        electronService.removeAllFileOperationLogListeners();
      } catch (error) {
        console.error("Failed to unsubscribe file operation logs:", error);
      }
    };
  }, [enqueueLogEntry]);

  useEffect(() => {
    const latestDraftUrl = localStorage.getItem("capcutMate.latestDraftUrl");
    if (latestDraftUrl && !textareaValue.trim()) {
      setTextareaValue(latestDraftUrl);
    }
  }, [textareaValue]);

  useEffect(() => {
    if (downloadPageRef.current) {
      downloadPageRef.current.scrollTop = downloadPageRef.current.scrollHeight;
    }
  }, [logs]);

  const handleDownload = async () => {
    const trimmedValue = textareaValue.trim();
    if (!trimmedValue) {
      toast.warn("请输入草稿地址，多个地址可以换行填写");
      return;
    }

    const valArray = trimmedValue.split("\n").map((line) => line.trim());
    setLogs([]);
    for (const val of valArray) {
      if (val) await saveFile(val);
    }
  };

  const installDraftInBrowser = async (draftUrl, targetId) => {
    const startedAt = new Date().toISOString();
    setLogs((prevLogs) => [
      ...prevLogs,
      {
        id: `browser-${targetId}`,
        level: "loading",
        message: `正在安装草稿 ${targetId} 到本地剪映目录`,
        time: startedAt,
      },
    ]);

    const response = await fetch(`${API_BASE_URL}/install_draft`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ draft_url: draftUrl }),
    });
    const data = await response.json();

    if (data.code && data.code !== 0) {
      throw new Error(data.message || "安装草稿失败");
    }

    const finishedAt = new Date().toISOString();
    setLogs((prevLogs) => [
      ...prevLogs,
      {
        id: `browser-${targetId}-done`,
        level: "success",
        message: `草稿 ${targetId} 已安装：${data.installed_path}`,
        time: finishedAt,
      },
    ]);
    appendBrowserHistory({
      id: targetId,
      draft_id: targetId,
      draft_url: draftUrl,
      installed_path: data.installed_path,
      time: finishedAt,
      source: "浏览器本地安装",
    });
    toast.success(`草稿 ${targetId} 已安装到剪映目录`);
  };

  const saveFile = async (value) => {
    const urlParams = new URLSearchParams(
      value.includes("?") ? value.split("?")[1] : ""
    );
    const targetId = urlParams.get("draft_id");

    if (!targetId) {
      toast.warn(`${value} 中缺少 draft_id 参数`);
      return;
    }

    try {
      if (isBrowserMode()) {
        await installDraftInBrowser(value, targetId);
        return;
      }

      const jsonData = await electronService.getUrlJsonData(value);
      if (jsonData?.code !== 0 || !jsonData?.files) {
        toast.error("获取文件列表失败，请确保您输入的地址可正常访问");
        return;
      }

      const matchedFiles = jsonData.files.filter((fileUrl) =>
        fileUrl.includes(targetId)
      );

      if (matchedFiles.length === 0) {
        toast.error("未找到包含 draft_id 的文件");
        return;
      }

      await electronService.saveFile({
        sourceUrl: value,
        remoteFileUrls: matchedFiles,
        targetId,
        isOpenDir: isDownloadOpen,
      });
      toast.success(`获取草稿 ${targetId} 成功`);
    } catch (error) {
      toast.error(`保存草稿失败：${error.message || error}`);
    }
  };

  const handleClearLogs = () => setLogs([]);

  return (
    <div className="download-page" ref={downloadPageRef}>
      <div className="container">
        <ExternalWebpage />

        <Textarea
          value={textareaValue}
          onChange={(val) => setTextareaValue(val)}
        />

        <Tabs
          onTabChange={(content) => setTextareaValue(content)}
          initialContent={textareaValue}
        />

        <DownloadControls
          isOpen={isDownloadOpen}
          isLoading={isLoading}
          onToggle={setIsDownloadOpen}
        />

        <DownloadButton
          onClick={handleDownload}
          isLoading={isLoading}
          setIsLoading={setIsLoading}
          textValue={textareaValue}
        />

        <LogModule logs={logs} onClear={handleClearLogs} />
      </div>
    </div>
  );
}

export default MainPage;
