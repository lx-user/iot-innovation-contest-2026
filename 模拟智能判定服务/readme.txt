====================================================
2026年物联网技能赛模拟赛题 配套
模拟智能判定服务 使用说明
====================================================

一、运行环境
- Python 3.8 及以上（仅使用标准库，无需 pip install，可断网运行）

二、启动方式
  方式1：双击运行 start_judge.bat（Windows）
  方式2：命令行执行
      python judge_server.py

  启动成功后控制台显示"模拟智能判定服务已启动"，
  浏览器访问 http://127.0.0.1:5000/ 可查看服务状态。
  按 Ctrl+C 停止服务。

三、接口说明
  接口地址：http://127.0.0.1:5000/judge
  请求方式：POST
  请求体 JSON：
      temp1    : 水槽01水温（数值）
      temp2    : 水槽02水温（数值）
      pressure : 管道压力（数值）
      flow     : 管道流量（数值）
  请求示例：
      {"temp1": 42.5, "temp2": 38.2, "pressure": 105.3, "flow": 1.8}

  返回数据 JSON：
      code    : 状态码，0 表示判定成功，非 0 表示判定失败
      status  : 系统运行状态，取值：
                normal（正常）、temp_high（水温过高）、temp_low（水温过低）、
                pressure_abnormal（压力异常）、flow_abnormal（流量异常）
      message : 判定结论的文字说明
      action  : 建议动作，取值：
                keep（保持现状）、stop_heating（停止加热）、start_heating（启动加热）、
                start_pump（启动水泵）、stop_pump（停止水泵）
  返回示例：
      {"code": 0, "status": "temp_high",
       "message": "水温超过上限（最高 51.0 ℃，上限 50.0 ℃），建议停止加热",
       "action": "stop_heating"}

四、判定阈值（定义在 judge_server.py 顶部，可自行修改；运行时优先读同目录 thresholds.json）
  温度上限 47.0 ℃，温度下限 43.0 ℃（B套题温度控制目标 45±2 ℃，滞环闭环）
  超温安全上限 50.0 ℃（超过立即切断加热，独立安全联锁）
  压力上限 15.0 kPa（超过停止水泵）
  流量安全阈值 0.05 L/min（泵2运转但流量过低时开水泵恢复循环，防干烧）
      注：本机为 5V 微型泵，实测 100% 挡约 0.4 L/min、50% 挡约 0.09 L/min，
      故阈值取 0.05（低于两挡实际值）。旧值 1.0 已废弃——它高于实际最大流量，
      会导致水泵一启动就恒判欠流。
  判定优先级：超压 > 欠流 > 超温安全 > 低温 > 闭环上限 > 正常

五、快速自测（另开一个命令行窗口）
  Windows PowerShell:
      Invoke-RestMethod -Uri http://127.0.0.1:5000/judge -Method Post `
        -ContentType "application/json" `
        -Body '{"temp1": 62, "temp2": 40, "pressure": 105, "flow": 1.8}'
  curl:
      curl -X POST http://127.0.0.1:5000/judge -H "Content-Type: application/json" ^
        -d "{\"temp1\": 62, \"temp2\": 40, \"pressure\": 105, \"flow\": 1.8}"

六、说明
  本服务为校内训练模拟用，用于替代正式比赛现场由组委会提供的
  "基于HTTP接口的智能判定服务"。正式比赛的接口地址、字段与阈值
  以现场发放的任务书及U盘资料为准。
