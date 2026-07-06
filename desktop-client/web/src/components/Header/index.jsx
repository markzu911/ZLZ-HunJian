import "./index.less";

function TopHeader({ onTabChange, selectedTab }) {
  const handleTabClick = (tab) => {
    onTabChange(tab);
  };

  return (
    <div className="top-header">
      <div className="top-nav">
        <div className="top-nav-item logo" onClick={() => handleTabClick("aiMix")}>
          <span className="logo-mark">CM</span>
          <span>CapCut Mate</span>
        </div>
        <div className="top-nav-group">
          <div
            className={`top-nav-item ${selectedTab === "aiMix" ? "active" : ""}`}
            onClick={() => handleTabClick("aiMix")}
          >
            AI 混剪
          </div>
          <div
            className={`top-nav-item ${selectedTab === "history" ? "active" : ""}`}
            onClick={() => handleTabClick("history")}
          >
            草稿历史
          </div>
          <div
            className={`top-nav-item ${selectedTab === "config" ? "active" : ""}`}
            onClick={() => handleTabClick("config")}
          >
            配置中心
          </div>
        </div>
        <button className="top-action" onClick={() => handleTabClick("aiMix")}>
          开始混剪
        </button>
      </div>
    </div>
  );
}

export default TopHeader;
