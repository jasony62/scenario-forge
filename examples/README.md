# 示例项目包

`default.sfproj.json` 是 default 项目的 **content** 范围快照：坐标网格、组卷规则、
审批策略、画像、场景卡、评分表与场景集；不含需求卡、评估报告、台账和待审提案。

```bash
# 导入成名为 default 的运行时项目（projects/ 不入库，随用随生）
python3 scripts/forge.py import-project --name default --file examples/default.sfproj.json
```

同名项目已存在时导入会返回 409 `CONFLICT`，不会覆盖。要整包备份（含台账与需求卡），
用 `export-project --scope full` 导出；包格式与校验规则见根目录 README「多项目与项目包」。
