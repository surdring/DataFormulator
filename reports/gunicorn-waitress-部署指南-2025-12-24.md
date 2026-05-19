# Data Formulator 生产部署指南：使用 gunicorn / waitress

本文档介绍如何在生产环境中使用 **gunicorn** 或 **waitress** 部署 Data Formulator，涵盖：

- 它们是什么
- 为什么需要它们（而不是 Flask 自带服务器）
- 在 Data Formulator 中如何使用
- 配置示例与参数说明
- 选择建议与常见问题

---

## 1. 背景与适用场景

开发阶段我们通常直接使用：

```bash
python -m data_formulator.app --port 5000 --dev
# 或仓库里的 ./local_server.sh
```

这会启动 Flask 内置开发服务器，优点是**简单**，但缺点明显：

- 单进程、并发能力有限；
- 缺乏超时/重启/守护等生产级特性；
- 不适合长期暴露在公网。

因此，在**生产环境**（或者内部长期运行服务）中，更推荐使用：

- **gunicorn**：Linux / Docker 环境下最常见的 Python WSGI 服务器；
- **waitress**：对 Windows 友好、配置简单的 WSGI 服务器。

---

## 2. 基础概念：WSGI 与 Flask 内置服务器的区别

### 2.1 WSGI 是什么？

- WSGI（Web Server Gateway Interface）是 Python Web 应用的**标准接口**。
- Flask 应用本质上是一个可调用对象 `app`，签名类似于：

  ```python
  from flask import Flask
  app = Flask(__name__)
  ```

- 任何遵循 WSGI 的服务器（gunicorn、waitress、uWSGI 等）都可以通过：

  ```bash
  gunicorn "模块路径:变量名"
  # 例如：gunicorn "data_formulator.app:app"
  ```

  来托管这个应用。

### 2.2 为什么不用 `app.run()` 上生产？

Flask 的 `app.run(...)`：

- **设计目标**：开发调试；
- 默认单进程、并发有限；
- 错误恢复、日志、资源控制都比较弱；
- 不方便与 Nginx、systemd 等常见基础设施集成。

WSGI 服务器（gunicorn/waitress）则提供：

- **多进程 / 多线程**，充分利用 CPU；
- 更好的**稳定性**（worker 崩溃自动拉起）；
- 更灵活的**配置**（超时、最大请求数、日志、守护进程等）；
- 更容易与 Nginx / 反向代理 / 容器平台集成。

---

## 3. Data Formulator 的 WSGI 入口与配置

### 3.1 WSGI 入口

Data Formulator 的 Flask 应用定义在：

```python
# py-src/data_formulator/app.py
app = Flask(__name__, static_url_path='', static_folder=...)
```

安装为包后，WSGI 入口为：

```text
data_formulator.app:app
```

所有 WSGI 服务器只要指向这个入口即可运行 Data Formulator。

### 3.2 环境变量控制行为

应用在 import 时会从环境变量读取一些开关，写入 `app.config['CLI_ARGS']`，主要包括：

- `EXEC_PYTHON_IN_SUBPROCESS`  
  是否在独立子进程中执行 Python 转换（更安全，但稍慢）；
- `DISABLE_DATABASE`  
  是否禁用 DuckDB / 表路由（纯前端 + 外部数据源场景可以关闭）；
- `DISABLE_FILE_UPLOAD`  
  是否禁用文件上传；
- `PROJECT_FRONT_PAGE`  
  是否只展示项目介绍页，而不进入主应用界面。

在 WSGI 模式下，你**通过环境变量**来配置上述行为，而不是命令行参数。

---

## 4. 使用 gunicorn 部署（Linux / Docker 推荐）

### 4.1 安装 gunicorn

```bash
pip install gunicorn
```

建议在虚拟环境中安装，与应用依赖隔离。

### 4.2 设置环境变量（示例）

```bash
export EXEC_PYTHON_IN_SUBPROCESS=true    # 可选：Python 转换在子进程中更安全
export DISABLE_DATABASE=false            # 可选：完全不需要表/数据库功能时可设为 true
export DISABLE_FILE_UPLOAD=false         # 可选：禁用上传时设为 true
export PROJECT_FRONT_PAGE=false          # 可选：只展示项目首页
```

### 4.3 启动命令示例

```bash
gunicorn "data_formulator.app:app" \
  --bind 0.0.0.0:5000 \
  --workers 4 \
  --timeout 120
```

#### 参数说明

- `--bind 0.0.0.0:5000`  
  监听所有网卡的 5000 端口。

- `--workers 4`  
  worker 数量（进程数）。建议参考：

  - 经验值：`workers ≈ 2 * CPU核数`，或者先从 `CPU核数` 开始；
  - Data Formulator 涉及 LLM 调用与数据处理，**CPU 和 I/O 都有压力**，可以先保守设定（如 2~4）再根据实际负载调整。

- `--timeout 120`  
  单个请求最长处理时间（秒）。  
  某些 LLM 调用或大数据转换可能比较慢，太短会导致请求被 gunicorn 杀掉；120 秒是一个相对安全的起点。

> 在生产环境中，通常还会：
> - 前面再挂一个 Nginx/Traefik 做反向代理与 HTTPS；
> - 使用 systemd/supervisor 管理 gunicorn 进程的启动和重启。

---

## 5. 使用 waitress 部署（Windows 友好）

### 5.1 安装 waitress

```bash
pip install waitress
```

### 5.2 设置环境变量

Windows CMD：

```bat
set EXEC_PYTHON_IN_SUBPROCESS=true
set DISABLE_DATABASE=false
set DISABLE_FILE_UPLOAD=false
set PROJECT_FRONT_PAGE=false
```

PowerShell：

```powershell
$env:EXEC_PYTHON_IN_SUBPROCESS = "true"
$env:DISABLE_DATABASE = "false"
$env:DISABLE_FILE_UPLOAD = "false"
$env:PROJECT_FRONT_PAGE = "false"
```

### 5.3 启动命令

```bash
waitress-serve --listen=0.0.0.0:5000 data_formulator.app:app
```

- `--listen=0.0.0.0:5000`：监听 5000 端口。
- `data_formulator.app:app`：与 gunicorn 一样，指向同一个 WSGI 入口。

waitress 会以单进程多线程的方式运行，对 Windows 环境非常友好；如果需要 HTTPS，同样可以在前面挂一个反向代理。

---

## 6. Flask 开发服务器 vs gunicorn / waitress 对比

| 维度             | Flask 自带 `app.run()`      | gunicorn                          | waitress                            |
| ---------------- | -------------------------- | --------------------------------- | ----------------------------------- |
| 典型场景         | 本地开发 / 调试            | Linux / Docker 生产部署          | Windows / 简单生产部署             |
| 并发与性能       | 单进程，有限               | 多进程，可利用多核                | 多线程，性能较好                    |
| 稳定性           | 进程挂掉需手动重启         | master 进程可重启 worker          | 稳定、易于与进程管理工具配合       |
| 配置灵活性       | 较弱                        | 参数丰富（worker、超时、日志等） | 参数较简单，但足够应对中小规模     |
| 部署复杂度       | 最低                        | 略高（需要命令行或服务脚本）     | 较低（单条命令即可）               |
| 是否推荐长期运行 | 不推荐                      | 推荐                               | 推荐                                |

---

## 7. 实战建议

1. **开发环境**：继续使用 `local_server.sh` 或 `python -m data_formulator.app --dev`，方便调试。
2. **Linux / 容器生产环境**：
   - 使用 `gunicorn "data_formulator.app:app"`；
   - 搭配 Nginx / Traefik / systemd；
   - 结合环境变量控制是否启用子进程 sandbox、数据库等。
3. **Windows 内网服务**：
   - 使用 `waitress-serve data_formulator.app:app`；
   - 若需要 HTTPS，可前置 IIS / Nginx on Windows。

如需进一步升级为“完整生产方案”（例如加 systemd unit 文件、Nginx 配置模板），可以在此文档基础上再补一节“运维配置示例”。
