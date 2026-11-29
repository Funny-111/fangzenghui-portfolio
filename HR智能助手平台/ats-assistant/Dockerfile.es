# ES 镜像：官方 elasticsearch:8.14.3 + 构建期安装同版本 IK 分词插件
# 版本约束：IK 插件版本必须与 ES 完全一致（8.14.3 ↔ analysis-ik-8.14.3）
FROM elasticsearch:8.14.3

# 官方镜像默认以 root 构建（entrypoint 启动时会自动降权到 elasticsearch 用户），可直接装插件
# 主源：InfiniLabs 官方分发站（境内网络可达）
# 备选源（主源失败时把 URL 换成）：
#   https://github.com/infinilabs/analysis-ik/releases/download/v8.14.3/analysis-ik-8.14.3.zip
RUN /usr/share/elasticsearch/bin/elasticsearch-plugin install --batch \
      "https://get.infini.cloud/elasticsearch/analysis-ik/8.14.3"
