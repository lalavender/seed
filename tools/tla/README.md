# TLA+ 工具

`tla2tools.jar` 来自 TLA+ Toolbox 官方分发：

```
https://tla.msr-inria.inria.fr/tlatoolbox/dist/tla2tools.jar
sha256: d532ba31aafe17afba1130f92410d9257454ff7393d1eb2fe032f0c07f352da5
```

本机运行：

```bash
java -cp tools/tla/tla2tools.jar tlc2.TLC -help
```

如果仓库迁移或需要重新获取，用上面的 URL 下载同名文件并核对 sha256。TLC 2.16 需要
Java 11 或更高版本；本机使用 OpenJDK 25。
