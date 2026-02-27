import threading
import random
from datetime import datetime, timedelta

from flask import Flask, render_template_string
from flask_socketio import SocketIO, emit
import paho.mqtt.client as mqtt

# -----------------------
# Flask App Setup
# -----------------------
app = Flask(__name__)
app.config["SECRET_KEY"] = "mqtt-dashboard"
socketio = SocketIO(app, cors_allowed_origins="*", async_mode="threading")

# -----------------------
# Global variables
# -----------------------
mqtt_broker = None
mqtt_client = None
topic_data = {}
active_charts = {}
chart_names = {}
known_topics = set()
MAX_HOURS = 48

# -----------------------
# MQTT Callback
# -----------------------
def on_mqtt_message(client, userdata, msg):
    try:
        value = float(msg.payload.decode())
    except Exception:
        return

    now = datetime.now()
    topic = msg.topic
    known_topics.add(topic)
    topic_data.setdefault(topic, [])
    topic_data[topic].append((now, value))

    cutoff = now - timedelta(hours=MAX_HOURS)
    topic_data[topic] = [(t, v) for t, v in topic_data[topic] if t >= cutoff]

    socketio.emit(
        "mqtt_update",
        {
            "topic": topic,
            "timestamp": now.strftime("%Y-%m-%d %H:%M:%S"),
            "value": value,
        },
    )

# -----------------------
# MQTT Loop
# -----------------------
def mqtt_loop(broker):
    global mqtt_client
    mqtt_client = mqtt.Client()
    mqtt_client.on_message = on_mqtt_message
    mqtt_client.connect(broker, 1883, 60)
    mqtt_client.subscribe("#")
    mqtt_client.loop_forever()

# -----------------------
# SocketIO Events
# -----------------------
@socketio.on("set_broker")
def set_broker(data):
    global mqtt_broker
    if mqtt_broker:
        return
    mqtt_broker = data["broker"]
    threading.Thread(target=mqtt_loop, args=(mqtt_broker,), daemon=True).start()

@socketio.on("request_topics")
def request_topics():
    emit("topic_list", sorted(known_topics))

@socketio.on("add_topics")
def add_topics(data):
    chart_id = data["chart_id"]
    topics = data["topics"]
    name = data.get("name", "Multi-Topic Diagramm")

    chart_names[chart_id] = name

    if chart_id not in active_charts:
        active_charts[chart_id] = {}

    datasets = []

    for topic in topics:
        color = f"hsl({random.randint(0,360)},70%,50%)"
        active_charts[chart_id][topic] = color
        topic_data.setdefault(topic, [])

        datasets.append({
            "topic": topic,
            "color": color,
            "data": [
                {"x": t.strftime("%Y-%m-%d %H:%M:%S"), "y": v}
                for t, v in topic_data[topic]
            ],
        })

    emit(
        "init_chart",
        {
            "chart_id": chart_id,
            "datasets": datasets,
            "name": name
        },
        broadcast=True,
    )

@socketio.on("remove_chart")
def remove_chart(data):
    chart_id = data["chart_id"]
    active_charts.pop(chart_id, None)
    chart_names.pop(chart_id, None)
    emit("remove_chart", {"chart_id": chart_id}, broadcast=True)

@socketio.on("request_state")
def request_state():
    charts_state = []

    for chart_id, topics in active_charts.items():
        datasets = []
        for topic, color in topics.items():
            datasets.append({
                "topic": topic,
                "color": color,
                "data": [
                    {"x": ts.strftime("%Y-%m-%d %H:%M:%S"), "y": v}
                    for ts, v in topic_data.get(topic, [])
                ],
            })

        charts_state.append({
            "chart_id": chart_id,
            "datasets": datasets,
            "name": chart_names.get(chart_id, "Multi-Topic Diagramm")
        })

    emit(
        "restore_state",
        {
            "broker_set": mqtt_broker is not None,
            "charts": charts_state
        },
    )

# -----------------------
# HTML + JS
# -----------------------
HTML = """
<!doctype html>
<html>
<head>
<meta charset="utf-8">
<title>MQTT Dashboard</title>
<script src="https://cdn.socket.io/4.7.5/socket.io.min.js"></script>
<script src="https://cdn.jsdelivr.net/npm/chart.js"></script>
<script src="https://cdn.jsdelivr.net/npm/chartjs-adapter-date-fns"></script>
<style>
body { background:#2b2b2b; color:white; font-family:sans-serif; margin:0; }
#charts { padding-bottom:90px; }
.chart { background:#1e1e1e; margin:20px; padding:10px; border-radius:8px; }
.chart-header { display:flex; justify-content:space-between; align-items:center; margin-bottom:5px; }
#add { position:fixed; bottom:20px; right:20px; font-size:32px; width:50px; height:50px; border-radius:50%; }
#modal { position:fixed; top:0; left:0; width:100%; height:100%; background:rgba(0,0,0,0.6); display:none; justify-content:center; align-items:center; }
#modal-content { background:#1e1e1e; padding:20px; border-radius:8px; min-width:300px; }
select, button, input { width:100%; padding:8px; margin-top:10px; }
.remove-btn { width:24px; height:24px; font-size:14px; line-height:14px; padding:0; margin:0; }
#rangeSelect { position:fixed; top:10px; right:20px; width:120px; }
</style>
</head>
<body>

<select id="rangeSelect">
  <option value="48">48h</option>
  <option value="24" selected>24h</option>
  <option value="12">12h</option>
</select>

<button id="add">+</button>
<div id="charts"></div>

<div id="modal">
  <div id="modal-content">
    <h3>Topics auswählen</h3>
    <input type="text" id="chartName" placeholder="Diagramm Name">
    <select id="topicSelect" multiple size="8"></select>
    <button onclick="confirmAdd()">Hinzufügen</button>
    <button onclick="closeModal()">Abbrechen</button>
  </div>
</div>

<script>
const socket = io();
const charts = {};
let selectedRange = 24;

document.getElementById("rangeSelect").onchange = e=>{
    selectedRange = parseInt(e.target.value);
    filterAllCharts();
};

socket.emit("request_state");

socket.on("restore_state", data => {
    if (!data.broker_set) {
        const broker = prompt("MQTT Broker IP:");
        socket.emit("set_broker", {broker});
    }
    data.charts.forEach(c=>{
        createChart(c.chart_id, c.datasets, c.name);
    });
});

document.getElementById("add").onclick = () => {
    socket.emit("request_topics");
};

socket.on("topic_list", topics => {
    const sel = document.getElementById("topicSelect");
    sel.innerHTML = "";
    topics.forEach(t => {
        const opt=document.createElement("option");
        opt.value=t;
        opt.innerText=t;
        sel.appendChild(opt);
    });
    document.getElementById("modal").style.display="flex";
});

function closeModal(){ document.getElementById("modal").style.display="none"; }

function confirmAdd(){
    const sel=document.getElementById("topicSelect");
    const selected=[...sel.selectedOptions].map(o=>o.value);
    if(selected.length===0) return;

    const name=document.getElementById("chartName").value || "Multi-Topic Diagramm";
    const chart_id="chart_"+Date.now();
    socket.emit("add_topics",{chart_id:chart_id, topics:selected, name:name});
    closeModal();
}

socket.on("init_chart", d=>{
    createChart(d.chart_id,d.datasets,d.name);
});

socket.on("remove_chart", d=>{
    if(charts[d.chart_id]){
        charts[d.chart_id].destroy();
        document.getElementById(d.chart_id).remove();
        delete charts[d.chart_id];
    }
});

socket.on("mqtt_update", d=>{
    Object.values(charts).forEach(chart=>{
        chart.data.datasets.forEach(ds=>{
            if(ds.label===d.topic){
                ds.originalData.push({x:d.timestamp,y:d.value});
            }
        });
    });
    filterAllCharts();
});

function filterAllCharts(){
    const cutoff = new Date();
    cutoff.setHours(cutoff.getHours()-selectedRange);

    Object.values(charts).forEach(chart=>{
        chart.data.datasets.forEach(ds=>{
            ds.data = ds.originalData.filter(p=> new Date(p.x)>=cutoff);
        });
        chart.update();
    });
}

function createChart(chart_id,datasets,name){
    if(charts[chart_id]) return;

    const div=document.createElement("div");
    div.className="chart";
    div.id=chart_id;

    const header=document.createElement("div");
    header.className="chart-header";

    const title=document.createElement("div");
    title.innerText=name;

    const btn=document.createElement("button");
    btn.innerText="X";
    btn.className="remove-btn";
    btn.onclick=()=>socket.emit("remove_chart",{chart_id});

    header.appendChild(title);
    header.appendChild(btn);
    div.appendChild(header);

    const canvas=document.createElement("canvas");
    div.appendChild(canvas);
    document.getElementById("charts").appendChild(div);

    charts[chart_id]=new Chart(canvas,{
        type:"line",
        data:{
            datasets:datasets.map(ds=>({
                label:ds.topic,
                data:[],
                originalData:ds.data.slice(),
                borderColor:ds.color,
                backgroundColor:ds.color,
                fill:false,
                parsing:{x:'x',y:'y'}
            }))
        },
        options:{
            animation:false,
            responsive:true,
            scales:{
                x:{ type:"time",
                    time:{ unit:"minute", tooltipFormat:"HH:mm", displayFormats:{minute:"HH:mm"} }
                },
                y:{ beginAtZero:false }
            }
        }
    });

    filterAllCharts();
}
</script>
</body>
</html>
"""

@app.route("/")
def index():
    return render_template_string(HTML)

if __name__ == "__main__":
    socketio.run(app, host="0.0.0.0", port=5000, allow_unsafe_werkzeug=True)
