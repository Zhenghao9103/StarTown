export const ACTIONS = [
  // key, 标签, 说明, 强调色, 街区
  ['auto', '先L4后A100', '先申请 L4，没有容量时自动改抢 A100', '#ff3d8b', 0],
  ['l4', '抢 L4', '只申请 L4 GPU', '#ff3d8b', 0],
  ['a100', '抢 A100', '只申请标准 A100 GPU', '#c74dff', 0],
  ['open', '打开界面', '在浏览器打开已就绪的 ComfyUI', '#39d0ff', 1],
  ['upload', '传成品到Drive', '把云端 output 成品同步到 Google Drive', '#4dffb0', 1],
  ['reconnect', '重连隧道', '重新建立本地 SSH 隧道', '#39d0ff', 1],
  ['cancel', '停止等待', '停止等待，并核对本次申请结果', '#ff4646', 2],
  ['release', '释放 GPU', '释放当前 Colab GPU（会二次确认）', '#ff9a3c', 2],
  ['check', '刷新状态', '查询 L4 / A100 资格和运行状态', '#59e1ff', 2],
];
export const STAGES = ['查资格', '抢卡', '装环境', '权重', '开界面'];
export const NUMS = ['①', '②', '③', '④', '⑤'];
export const STAGE_COLORS = ['#36e39a', '#ff3d8b', '#ffb43b', '#ffd25a', '#59c7ff'];
export const PILL = {
  '待机': ['#EFE9F6', '#5B4B75'], '抢卡中': ['#FFE1EC', '#C2265F'], '部署中': ['#E7E4FF', '#4B3BB8'],
  '上传中': ['#DDF0FF', '#1A5FA8'], '运行中': ['#DDF7E8', '#12704A'], '已取消': ['#FFF1D9', '#8A5A12'], '异常': ['#FFE4E4', '#B4232B'],
};
export const FLOW = { '待机': '#3a5a8a', '抢卡中': '#ff3d8b', '部署中': '#8a6bff', '上传中': '#39a0ff', '运行中': '#36e39a', '已取消': '#ffb03b', '异常': '#ff4040' };
export const SPRITE = { cols: 8, rows: 11, frames: [6, 8, 8, 4, 5, 8, 6, 6, 6, 8, 8],
  row: { '待机': 10, '抢卡中': 6, '部署中': 7, '上传中': 9, '运行中': 8, '已取消': 4, '异常': 5 } };

