# 贡献指南

感谢你愿意参与 Open Smart-Factory。这份文档只讲**怎么提交一个能被合并的改动**，
不讲代码怎么写——代码风格看仓库里现有代码，它们本身就是范本。

---

## 一、先跑起来

```bash
python -m venv .venv
.venv/Scripts/pip install -r requirements.txt    # Windows
# source .venv/bin/activate && pip install -r requirements.txt   # macOS / Linux

.venv/Scripts/python manage.py migrate
.venv/Scripts/python manage.py seed_demo
.venv/Scripts/python manage.py seed_dicts
.venv/Scripts/python manage.py sync_roles
.venv/Scripts/python manage.py runserver
```

打开 `http://127.0.0.1:8000/app/`。演示账号见 [README](README.md) 第二节。

---

## 二、提交前必须过的两道闸

### 1. 静态约束检查（秒级）

```bash
bash tools/check.sh
# Windows 无 bash：powershell -NoProfile -ExecutionPolicy Bypass -File tools/check.ps1
```

它检查 UI token 是否走主题变量、字号是否在 7 档刻度内、间距是否合法、
每个非登录输入框是否声明了 `autocomplete`。**违反会被 CI 拦住。**

### 2. 单元测试

```bash
.venv/Scripts/python manage.py test
```

改动涉及以下任一项时，还必须跑真浏览器探针 `bash tools/probes/run.sh`：

- 布局常量（`mdm/views.py` 的 `W/H/GAP/LANE_H/...`）
- 泳道带与中缝切分（`static/js/scene_process.js`）
- 图层契约（visible / locked / audience）
- 拓扑渲染（`static/js/twin_topology.js`）

---

## 三、代码约定（摘要）

| 约定 | 说明 |
|---|---|
| 注释写"为什么" | 不写"这行在赋值"，写"这里为什么必须加锁"。项目代码即教材 |
| 优先 Django 原生 | 能用 ModelAdmin / 表单 / 权限 / 迁移解决的，不引第三方框架 |
| 前端无构建链 | 不引入需要打包的 UI 框架运行时；三方资源必须 vendor 到 `static/vendor/` 并保留许可证 |
| 数据脱敏 | 厂商名、内网 IP、真实人名、客户名一律用中性代号；见 README 第九节 |
| 迁移不可改 | 已提交的 migration 不修改，要改就新增一条 |

---

## 四、提交（commit）纪律

这一节来自真实事故：一个前端提交把另一位同学的文档改动一起带走了，commit message 一个字没提。
原因是裸 `git commit` 提交的是**整个索引**，与"我 add 了哪些文件"无关。

**四条规则：**

1. **不许 `git add -A` / `-u` / `.`**，只用 `git add <明确文件路径>`。
2. 提交前 `git diff --cached --stat` —— 一行看清这次真会进提交的东西。
3. 提交用 `git commit -- <明确路径>` —— `--only` 语义，物理上不可能带进别人 staged 的东西。
4. 提交前 `git diff -- <明确路径>` —— 唯一能发现"同一文件里混进了别人改动"的动作。

**提交信息格式：**

```
feat(mdm): 物料多单位换算表
fix(wms): 收货上架时库位占用未释放
docs(twin): 补图层契约说明
```

一个提交只做一件事。改到响应字段 / 端点 / 查询参数时，**同一个提交里必须同步改契约文档**
（`docs/` 下对应文件），否则契约会立刻落后于实现。

---

## 五、Pull Request

- 标题写清楚改了什么，正文写**为什么**改、验了什么。
- 截图 / 录屏：UI 改动必附。
- 关联 issue：`Closes #12`。
- CI 未过不合并；评审意见未处理不合并。

---

## 六、不接受的内容

- 引入 GPL / AGPL / SSPL / BUSL 依赖（会传染整个项目）。
- 提交真实客户数据、真实设备清单、内网地址。
- 把第三方厂商名写进代码标识符或演示数据。
- 大规模格式化造成的"整文件 diff"（没法评审）。

---

有任何拿不准的，先开 issue 问，比做完被拒好。
