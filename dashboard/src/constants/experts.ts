/**
 * 单专家模式前端开关。
 *
 * 与后端 `octop.infra.agents.lockdown` 保持一致：本部署固定一个 3D 生成工作台专家，
 * 隐藏「新建专家 / 从市场安装 / 添加云专家」入口与各专家卡片上的「删除」按钮。
 * 后端接口守卫才是强制约束；这里仅做界面收口。
 */
export const SINGLE_EXPERT_LOCK = true;

/** 受保护的固定专家 id，与后端 lockdown.FIXED_EXPERT_ID 一致。 */
export const FIXED_EXPERT_ID = "ZYVMVW";
