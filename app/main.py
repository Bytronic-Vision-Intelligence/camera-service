from dependencies.state_machine.camera_state_machine import CameraSM
from dependencies import loadConfig, logging_setup
from dependencies.mqtt_log_handler_class import MqttLogHandlerClass

#: <project>/<SERVICE_NAME>/<camera_id>/logs
SERVICE_NAME = "camera"


def main(argv=None) -> int:
    args = loadConfig.parse_cli(argv)
    config = loadConfig.get_config(args.config)
    logging_setup.configure((config.get("logging") or {}).get("level", logging_setup.DEFAULT_LEVEL))
    camera_id = ((config.get("service") or {}).get("camera") or {}).get("camera_id")
    MqttLogHandlerClass.attach(config, SERVICE_NAME, camera_id)
    camera_sm = CameraSM(config)
    while True:
        camera_sm.runtime()

if __name__ == "__main__":
    raise SystemExit(main())
