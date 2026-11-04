from dependencies import loadConfig, logging_setup
from dependencies.mqtt_log_handler_class import MqttLogHandlerClass
from dependencies.state_machine.database_state_machine import DatabaseStateMachine
import argparse
import logging

#: <project>/<SERVICE_NAME>/<service_id>/logs
SERVICE_NAME = "database"

logger = logging.getLogger(__name__)

def main(config_path:str=""):
    config = loadConfig.get_config(config_path)
    log_settings = config.get("logging") or {}
    logging_setup.configure(log_settings.get("level", logging_setup.DEFAULT_LEVEL))
    mqtt_logs = MqttLogHandlerClass.from_config(config, SERVICE_NAME)
    if mqtt_logs is not None:
        logging.getLogger().addHandler(mqtt_logs)
        logger.info("Publishing %s and above to %s", logging.getLevelName(mqtt_logs.level), mqtt_logs.topic)
    logger.info("%s starting", config.get('service_id', 'database_1'))
    databases_sm = DatabaseStateMachine(config)
    while True:
        databases_sm.runtime()

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="get config directory")
    parser.add_argument("--config", type= str, help="the location of the config file")
    args = parser.parse_args()
    config_path = args.config
    main(config_path)
