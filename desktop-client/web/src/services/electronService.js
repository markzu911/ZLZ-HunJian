import axios from "axios";

const LOCAL_API_BASE = "http://127.0.0.1:30000/openapi/capcut-mate/v1";

const isElectron = () => Boolean(window?.electronAPI);

const mockElectronAPI = {
  getConfigData: async () => {
    try {
      const response = await axios.get(`${LOCAL_API_BASE}/local_config`, {
        timeout: 5000,
      });
      return { targetDirectory: response.data?.draft_save_path || "" };
    } catch (error) {
      console.error("Failed to load local backend config:", error);
      return { targetDirectory: "" };
    }
  },
  getDownloadLog: async () => [],
  onFileOperationLog: () => () => {},
  removeAllFileOperationLogListeners: () => {},
  getUrlJsonData: async (url) => {
    try {
      const response = await axios.get(url, { timeout: 30000 });
      return response.data;
    } catch (error) {
      console.error("Failed to fetch URL JSON data:", error);
      return { code: -1, message: "Browser fetch failed" };
    }
  },
  saveFile: async () => ({
    success: false,
    message: "Browser mode uses the local backend install endpoint.",
  }),
  clearDownloadLog: () => {},
  openExternalUrl: (url) => {
    window.open(url, "_blank");
  },
  updateDraftPath: async () => ({
    success: false,
    message: "浏览器版不能弹出系统路径选择器，请在输入框中手动输入剪映草稿路径，然后点击保存。",
  }),
  saveDraftPath: async (path) => {
    try {
      const response = await axios.post(
        `${LOCAL_API_BASE}/local_config`,
        { draft_save_path: path },
        { timeout: 10000 }
      );
      return {
        success: true,
        targetDir: response.data?.draft_save_path || path,
        message: "剪映草稿路径已保存",
      };
    } catch (error) {
      console.error("Failed to save draft path:", error);
      return {
        success: false,
        message: error?.response?.data?.message || error.message || "保存路径失败",
      };
    }
  },
  detectDraftPath: async () => {
    try {
      const response = await axios.get(`${LOCAL_API_BASE}/local_config`, {
        timeout: 5000,
      });
      return { targetDirectory: response.data?.draft_save_path || "" };
    } catch (error) {
      console.error("Failed to detect draft path:", error);
      return { targetDirectory: "" };
    }
  },
  checkUrlAccess: async (url) => {
    try {
      const response = await axios.head(url, { timeout: 5000 });
      return { accessible: response.status < 400 };
    } catch (error) {
      console.error("Failed to check URL access:", error);
      return { accessible: false };
    }
  },
  getHistoryRecord: async () => [],
  getAppVersion: async () => null,
};

const electronAPI = {
  getConfigData: async () => window.electronAPI.getConfigData(),
  getDownloadLog: async () => window.electronAPI.getDownloadLog(),
  onFileOperationLog: async (callback) =>
    window.electronAPI.onFileOperationLog(callback),
  removeAllFileOperationLogListeners: () => {
    window.electronAPI.removeAllFileOperationLogListeners();
  },
  getUrlJsonData: async (url) => window.electronAPI.getUrlJsonData(url),
  saveFile: async (options) => window.electronAPI.saveFile(options),
  clearDownloadLog: () => {
    window.electronAPI.clearDownloadLog();
  },
  checkUrlAccess: async (url) => window.electronAPI.checkUrlAccess(url),
  openExternalUrl: (url) => {
    window.electronAPI.openExternalUrl(url);
  },
  updateDraftPath: async () => window.electronAPI.updateDraftPath(),
  saveDraftPath: async (path) => {
    try {
      const response = await axios.post(
        `${LOCAL_API_BASE}/local_config`,
        { draft_save_path: path },
        { timeout: 10000 }
      );
      return {
        success: true,
        targetDir: response.data?.draft_save_path || path,
        message: "剪映草稿路径已保存",
      };
    } catch (error) {
      console.error("Failed to save draft path:", error);
      return {
        success: false,
        message: error?.response?.data?.message || error.message || "保存路径失败",
      };
    }
  },
  detectDraftPath: async () => window.electronAPI.getConfigData(),
  getHistoryRecord: async () => window.electronAPI.getHistoryRecord(),
  getAppVersion: async () => window.electronAPI.getAppVersion(),
};

const electronService = isElectron() ? electronAPI : mockElectronAPI;

export default electronService;
