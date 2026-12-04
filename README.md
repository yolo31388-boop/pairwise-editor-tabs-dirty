# pairwise-editor-tabs-dirty

## 领域

应用开发

## 主题

多标签编辑与脏标记

## 说明

脏标记按内容比对、切换按实例隔离、关闭按逐个确认。

## 目录

- `desktop/__init__.py`
- `desktop/editortabs.py`：15 个待实现函数，当前全部抛出 `NotImplementedError`
- `tests/test_editortabs.py`：15 个参数化用例
- `conftest.py`：把仓库根目录加入 `sys.path`

## 运行

```bash
python -m pytest -q
```

初始状态：15 个用例全部失败。
