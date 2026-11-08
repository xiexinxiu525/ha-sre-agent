# Kong DB-less 宣告式設定範本。
# 由 scripts/render_gateway_config.py 代入 API key 後產生 gateway/kong.yml。
#
# 對應職缺中 Apigee AI Gateway 要驗證的四件事：
#   身份驗證  → key-auth（API key）+ acl（操作員 / 核准者分權）
#   流量控管  → rate-limiting、request-size-limiting
#   安全防護  → 核准路由只開放給 approvers、隱藏憑證不轉傳給後端
#   監控      → prometheus 指標、correlation-id 追蹤每個請求

_format_version: "3.0"

services:
  - name: sre-agent
    url: http://agent-api:8000
    connect_timeout: 5000
    read_timeout: 180000        # Agent 會呼叫 LLM 多次，給足時間
    routes:
      # 操作員與核准者都能用：問問題、診斷、查看提案
      - name: agent
        paths: ["/agent"]
        strip_path: false
        methods: [GET, POST]
        plugins:
          - name: acl
            config:
              allow: [operators, approvers]
              hide_groups_header: false

      # 只有核准者能用：核准、拒絕、回滾、查看稽核紀錄
      # 前綴較長，所以優先於 /agent 被比對
      - name: agent-admin
        paths: ["/agent/admin"]
        strip_path: false
        methods: [GET, POST]
        plugins:
          - name: acl
            config:
              allow: [approvers]
              hide_groups_header: false

    plugins:
      - name: key-auth
        config:
          key_names: [apikey]
          hide_credentials: true
      - name: rate-limiting
        config:
          minute: 20
          hour: 300
          policy: local
          limit_by: consumer
      - name: request-size-limiting
        config:
          allowed_payload_size: 64
          size_unit: kilobytes

plugins:
  - name: prometheus
    config:
      status_code_metrics: true
      latency_metrics: true
      bandwidth_metrics: true
      per_consumer: true
  - name: correlation-id
    config:
      header_name: X-Request-ID
      generator: uuid
      echo_downstream: true

consumers:
  - username: operator
    keyauth_credentials:
      - key: ${OPERATOR_API_KEY}
    acls:
      - group: operators
  - username: approver
    keyauth_credentials:
      - key: ${APPROVER_API_KEY}
    acls:
      - group: approvers
