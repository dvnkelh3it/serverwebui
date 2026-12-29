from flask import *
from subprocess import check_output
import psutil
import zfscheck
from os import system
from threading import *
from db import *
import gpu
import logging
from datetime import datetime
from flask import Response
import smartcheck
import storage
import docker_api
import json
import metrics
from flask_sock import Sock
from logging.handlers import RotatingFileHandler
import traceback
import fastfetch_parse
from time import sleep
from settings import *

initialize_db()
if not settings_are_valid():
    create_default()

now = datetime.now()
dt_string = now.strftime("%d_%m_%Y_%H_%M_%S")
app = Flask(__name__)
sock = Sock(app)
app_settings = read_settings()

log_levels = {
    'debug': logging.DEBUG,
    'info': logging.INFO,
    'warning': logging.WARNING,
    'error': logging.ERROR,
    'critical': logging.CRITICAL
}
max_size = app_settings['max_size'] * 1000
backup_count = app_settings['max_files']
log_level = log_levels[app_settings['log_level']]

handler = RotatingFileHandler('log/main.log', maxBytes=max_size, backupCount=backup_count)
handler.setLevel(log_level)
formatter = logging.Formatter('[%(levelname)s] [%(asctime)s] - %(message)s')
handler.setFormatter(formatter)
app.logger.addHandler(handler)
app.logger.setLevel(log_level)
log = app.logger
app.secret_key = 'nigga' #not tryna make it secure, only used because it's required to use flash()

pools = zfscheck.poolname()
if type(pools) != int:
    zfs_is_installed = True
    app.logger.info("zpool command test successful")
else:
    zfs_is_installed = False
    if pools == 127:
        app.logger.warning("Disabling ZFS information parsing, the command is not available.")
    else:
        app.logger.error("Disabling ZFS information parsing, command failed with code " + pools)

def nospace(string):
    """Removes spaces from a string"""
    result = ""
    for char in string:
        if char != " ":
            result += char
    return result

@app.route('/')
def index():
    return render_template('index.html')

@sock.route("/ws/metrics")
def ws_metrics(ws):
    """Push metrics.snapshot() JSON at the configured refresh rate.

    Falls back to 2000 ms when settings cannot be read or contain
    no usable refresh_rate.  Client disconnects end the loop
    gracefully instead of propagating an exception.
    """
    while True:
        try:
            refresh_rate = read_settings().get("refresh_rate", 2000)
            if not isinstance(refresh_rate, (int, float)) or refresh_rate <= 0:
                refresh_rate = 2000
        except Exception:
            refresh_rate = 2000
        try:
            ws.send(json.dumps(metrics.snapshot()))
        except Exception:
            break
        try:
            sleep(refresh_rate / 1000)
        except Exception:
            break

@app.route('/cpu_util')
def get_cpu_util():
    try:
        value = metrics.cpu_util()
        if value is None:
            raise ValueError("CPU usage unavailable")
        return jsonify(cpu_util = value)
    except Exception as e:
        log.error(f"Couldn't retrieve the CPU usage: {e}")
        return Response(
            f"Couldn't retrieve the CPU usage: {e}",
            status=500
        )

@app.route('/gpu_util')
def get_gpu_util():
    try:
        result = metrics.gpu_metrics()
        if result is None:
            raise ValueError("GPU usage unavailable")
        return [v if v is not None else "NaN" for v in result["util"]]
    except Exception as e:
        log.error(f"Couldn't retrieve the GPU usage: {e}")
        return Response(
            f"Couldn't retrieve the GPU usage: {e}",
            status=500
        )

@app.route('/ram_util')
def get_ram_util():
    try:
        value = metrics.ram_util()
        if value is None:
            raise ValueError("RAM usage unavailable")
        return jsonify(ram_util = str(value))
    except Exception as e:
        log.error(f"Couldn't retrieve the RAM usage: {e}")
        return Response(
            f"Couldn't retrieve the RAM usage: {e}",
            status=500
        )

@app.route('/vram_util')
def get_vram_util():
    try:
        result = metrics.gpu_metrics()
        if result is None:
            raise ValueError("VRAM usage unavailable")
        return [v if v is not None else "NaN" for v in result["vram_percent"]]
    except Exception as e:
        log.error(f"Couldn't retrieve the VRAM usage: {e}")
        return Response(
            f"Couldn't retrieve the VRAM usage: {e}",
            status=500
        )

@app.route('/cpu_temp')
def get_cpu_temp():
    try:
        value = metrics.cpu_temp()
        if value is None:
            raise ValueError("CPU temperature unavailable")
        return jsonify(cpu_temp = str(int(value)))
    except Exception as e:
        log.error(f"Couldn't retrieve the CPU temperature: {e}")
        return Response(
            f"Couldn't retrieve the CPU temperature: {e}",
            status=500
        )

@app.route('/gpu_temp')
def get_gpu_temp():
    try:
        result = metrics.gpu_metrics()
        if result is None:
            raise ValueError("GPU temperature unavailable")
        return [v if v is not None else "NaN" for v in result["temp"]]
    except Exception as e:
        log.error(f"Couldn't retrieve the GPU temperature: {e}")
        return Response(
            f"Couldn't retrieve the GPU temperature: {e}",
            status=500
        )

@app.route('/cpu_pwr')
def get_cpu_pwr():
    try:
        value = metrics.cpu_power()
        if value is None:
            raise ValueError("CPU power usage unavailable")
        return jsonify(cpu_pwr = str(value))
    except Exception as e:
        log.error(f"Couldn't retrieve the CPU power usage: {e}")
        return Response(
            f"Couldn't retrieve the CPU power usage: {e}",
            status=500
        )

@app.route('/gpu_pwr')
def get_gpu_pwr():
    try:
        # gpu.py already converts power to watts for every vendor.
        result = metrics.gpu_metrics()
        if result is None:
            raise ValueError("GPU power usage unavailable")
        return [v if v is not None else "NaN" for v in result["power"]]
    except Exception as e:
        log.error(f"Couldn't retrieve the GPU power usage: {e}")
        return Response(
            f"Couldn't retrieve the GPU power usage: {e}",
            status=500
        )

@app.route('/sysinfo')
def get_sysinfo():
    try:
        return jsonify(fastfetch_parse.parseOutput())
    except Exception as e:
        log.error(f"Couldn't retrieve system information: {e}")
        return Response(
            f"Couldn't retrieve system information: {e}",
            status=500
        )

@app.route('/shutdown')
def shutdown_pc():
    try:
        shutdown_command = check_output('shutdown -h -t 10 2>&1', shell=True, encoding='cp850').split(',')[0]
        log.info("The system is shutting down in 10 seconds.")
        return jsonify(shutdown_comm = shutdown_command)
    except Exception as e:
        log.error(f"Couldn't shut down the system: {e}")
        return Response(
            f"Couldn't shut down the system: {e}",
            status=500
        )

@app.route('/reboot')
def reboot_pc():
    log.info("System restarting!")
    system("reboot")

@app.route('/get_links')
def links():
    try:
        return jsonify(get_links())
    except Exception as e:
        log.error(f"Couldn't retrieve links: {e}")
        return Response(
            f"Couldn't retrieve links: {e}",
            status = 500
        )

@app.route('/edit_links', methods = ["GET", "POST"])
def edit_links():
    if request.method == "POST":
        name = request.form.get("link-name")
        url = request.form.get("link-url")

        try:
            create_link(name, url)
            log.info(f"Created link '{name}', URL: {url}")
        except Exception as e:
            log.error(f"Couldn't create new link: {e}")
            flash("Couldn't create link. Check the logs for further information")
            return redirect(url_for("edit_links"))
    return render_template('edit_links.html')

@app.route('/del_all', methods=["POST"])
def delete_all_links():
    try:
        delete_all()
        log.info('Deleted all links')
        return Response(
            f"Deleted all links",
            status=200
        )
    except Exception as e:
        log.error(f"Couldn't delete all the links: {e}")
        return Response(
            f"Couldn't delete all the links: {e}",
            status=500
        )

@app.route('/del_link', methods = ["POST"])
def delete_link_url():
    link_id = request.get_json()

    try:
        delete_link(link_id)
        log.info(f"Deleted link #{link_id}")
        return Response(
            f"Deleted link #{link_id}",
            status=200
        )
    except Exception as e:
        log.error(f"Couldn't delete link #{link_id}: {e}")
        return Response(
            f"Couldn't delete link #{link_id}: {e}",
            status=500
        )

@app.route('/pools_name')
def get_pools_name():
    if zfs_is_installed:
        try:
            return jsonify(zfscheck.poolname())
        except Exception as e:
            log.error(f"Couldn't retrieve the ZFS pools in the system: {e}")
            return Response(
                f"Couldn't retrieve the ZFS pools in the system: {e}",
                status=500
            )
    else:
        return Response(status=501)

@app.route('/get_disks')
def get_disks_from_pool():
    if zfs_is_installed:
        try:
            pool = request.args["pool"]
            display = request.args.get("display")
            if display not in ("short", "full"):
                display = read_settings().get("zfs_disk_names", "short")
                if display not in ("short", "full"):
                    display = "short"
            zfsinfo = zfscheck.zfscheck(pool, display=display)
            return jsonify(zfsinfo)
        except Exception as e:
            log.error(f"Couldn't check the status of the ZFS pool '{pool}': {e}")
            return Response(
                f"Couldn't check the status of the ZFS pool '{pool}': {e}",
                status=500
            )
    else:
        return Response(status=501)

@app.route('/pool_stats')
def get_pool_stats():
    if zfs_is_installed:
        try:
            pool = request.args["pool"]
            pool_stats = zfscheck.getpoolinfo(pool)
            return jsonify(pool_stats)
        except Exception as e:
            log.error(f"Couldn't retrieve information about the ZFS pool '{pool}': {e}")
            return Response(
                f"Couldn't retrieve information about the ZFS pool '{pool}': {e}",
                status=500
            )
    else:
        return Response(status=501)

@app.route('/settings', methods=["GET", "POST"])
def settings():
    if request.method == "POST":
        try:
            settings = {
                'max_files' : int(request.form.get("files-num")),
                'log_level' : request.form.get("log-selector"),
                'refresh_rate' : int(request.form.get("refresh-num")),
                'max_size' : int(request.form.get("size-num")),
                'active_fans' : request.form.get("active-fans"),
                'zfs_disk_names' : request.form.get("zfs-disk-names")
            }
            edit_settings(settings)

            log.info("Settings changed successfully")
            return redirect(url_for("settings"))
        except Exception as e:
            log.error(f"Couldn't change settings: {e}")
            flash("Couldn't change settings. Check the logs for further information")
            return redirect(url_for("settings"))
    return render_template("settings.html")

@app.route('/get_settings')
def get_settings():
    try:
        return jsonify(read_settings())
    except Exception as e:
        log.error(f"Couldn't retrieve settings: {e}")
        return Response(status=500)

@app.route('/reset_settings', methods = ["POST"])
def reset_settings():
    try:
        create_default()

        log.info("Restored default settings")
        return Response(status=200)
    except Exception as e:
        log.error(f"Couldn't restore the default settings: {e}")
        return Response(status=500)

@app.route('/gpu_fan_speed')
def get_gpu_fan_speed():
    try:
        result = metrics.gpu_metrics()
        if result is None:
            raise ValueError("GPU fan speed unavailable")
        return jsonify([v if v is not None else "NaN" for v in result["fan"]])
    except Exception as e:
        log.error(f"Couldn't retrieve the GPU fan speed: {e}")
        return Response(
            f"Couldn't retrieve the GPU fan speed {e}",
            status=500
        )

@app.route('/system_fans_speed')
def get_system_fans_speed():
    try:
        group = request.args["group"]
        result = metrics.fans(group)
        if result is None:
            raise ValueError("System fan speed unavailable")
        return jsonify(result)
    except Exception as e:
        log.error(f"Couldn't retrieve the speed of the fans in the system: {e}")
        return Response(status=500)

@app.route('/smart_data')
def get_smart_data():
    drive = request.args["drive"]
    try:
        return jsonify(smartcheck.smartcheck(drive))
    except Exception as e:
        log.error(f"Couldn't retrieve SMART data: {e}")
        return Response(
            f"Couldn't retrieve SMART data: {e}",
            status=500
        )

@app.route('/get_drives')
def get_drives():
    try:
        return smartcheck.get_drives()
    except Exception as e:
        log.error(f"Couldn't retrieve drives in the system: {e}")
        return Response(
            f"Couldn't retrieve drives in the system: {e}",
            status=500
        )

@app.route('/edit_link', methods = ["POST"])
def edit_link():
    try:
        data = request.get_json()

        name = data[0]
        url = data[1]
        id = data[2]

        mod_link(name, url, id)
        log.info(f"Modified link #{id}")
        return Response(
            f"Modified link #{id}",
            status=200
        )
    except Exception as e:
        log.error(f"Couldn't modify link #{id}: {e}")
        return Response(
            f"Couldn't modify link #{id}",
            status=500
        )

@app.route('/get_storage_usage')
def get_storage_usage():
    try:
        return jsonify(storage.get_storage_usage())
    except Exception as e:
        log.error(f"Couldn't retrieve storage usage: {e}")
        return Response(
            "Couldn't retrieve storage usage",
            status=500
        )

@app.route('/docker/containers')
def get_docker_containers():
    if not docker_api.docker_available():
        return Response("Docker is not available", status=501)
    try:
        return jsonify(docker_api.list_containers())
    except Exception as e:
        log.error(f"Couldn't retrieve Docker containers: {e}")
        return Response(
            f"Couldn't retrieve Docker containers: {e}",
            status=500
        )

@app.route('/docker/stats')
def get_docker_stats():
    if not docker_api.docker_available():
        return Response("Docker is not available", status=501)
    try:
        return jsonify(docker_api.get_container_stats())
    except Exception as e:
        log.error(f"Couldn't retrieve Docker container stats: {e}")
        return Response(
            f"Couldn't retrieve Docker container stats: {e}",
            status=500
        )

@app.route('/docker/containers/<container_id>/<action>', methods=["POST"])
def docker_container_action(container_id, action):
    try:
        docker_api.container_action(container_id, action)
        return Response(
            f"Container {container_id} action '{action}' succeeded",
            status=200
        )
    except ValueError as e:
        return Response(
            f"Invalid container action '{action}': {e}",
            status=400
        )
    except Exception as e:
        log.error(f"Couldn't perform Docker action '{action}' on container {container_id}: {e}")
        return Response(
            f"Couldn't perform Docker action '{action}' on container {container_id}: {e}",
            status=502
        )

@app.route('/netio')
def get_netio():
    try:
        interface = request.args['interface']
        result = metrics.netio_rate(interface)
        if result is None:
            raise ValueError("Network IO unavailable")
        return result
    except Exception as e:
        log.error(f"Couldn't retrieve network IO: {e}")
        return Response(
            f"Couldn't retrieve network IO: {e}",
            status=500
        )

log.info("App started succesfully")
#Riccardo Luongo, 29/05/2025
