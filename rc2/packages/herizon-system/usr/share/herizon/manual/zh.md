# Herizon Linux · 简体中文手册

安装前请备份文件。在 Chat 中打开 Manual 可离线阅读帮助。确认更改前请检查权限。

## Keyboard · Xfce

键盘
打开键盘设置。在“布局”选项卡中，如有需要请关闭“使用系统默认值”，添加布局并测试。中文、日文或韩文可能还需要单独的输入法。

系统语言
此选择器只更改指南。安装时，请在安装程序页面选择地区和键盘。某些系统和应用翻译需要额外的语言包。

在已安装的系统中，在终端输入 locale -a 以列出可用区域设置。管理员可以选择其中一项，例如：
sudo update-locale LANG=zh_CN.UTF-8
注销并重新登录。某些应用和输入法需要各自的软件包与设置。

重启后，实时会话中的更改可能丢失。实时账户没有管理员权限；安装系统后使用管理员账户安装软件包。

## Herizon Search

打开 Settings → Native search scope…，选择 Restricted。检查 Roots 和 Exclusions，然后选择 Apply as owner 并验证身份。

## 日常操作

在 Chat 中打开 Manual，选择简体中文并输入关键词。按回车键查找下一处。

用 Thunar 查找文件。用 Writer 打开 Word 文档，先另存副本再编辑。

更新前请备份数据。如果不清楚授权请求的用途，请取消操作。
