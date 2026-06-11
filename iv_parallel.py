#!/usr/bin/env python3
# NOTE: upload will not work on prototype modules because of strict validation form py4dbupload; for thermal user on pccmslab1 I have fixed it locally by changing py4dbupload/modules/Utils.py line 42 to: r = re.compile('PS_(?:16|26|40)_(?:05_)?(?:IBA|IPG|BRN|FNL|DSY)-[0-9]{5}')
# Assuming that the RampUp speed of CAEN is already set to 10 V/s

import sys
import select
import time
import socket
import json
from datetime import datetime
import os
import numpy as np
import argparse
import shlex
import subprocess
import tempfile
from datetime import timedelta 
from influxdb_client import InfluxDBClient 
from influxdb_client.client.write_api import SYNCHRONOUS 
import requests

INFLUX_AVAILABLE = True 
# Global variable to cache the query API object
_influx_query_api = None
# local db variables
API_URL = "http://192.168.0.45:5000"


class tcp_util():
    """Utility class for tcp
    comunication management. """
    def __init__(self, ip, port):
        self.ip          = ip
        self.port        = port
        self.socket      = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.socket.settimeout(0.5)
        self.headerBytes = 4

        self.connectSocket()
        pass

    def __del__ (self):
        """Desctuctor, closes socket"""
        try:
            self.closeSocket()
        except:
            pass

    def connectSocket(self):
        """Connects socket"""
        self.socket.connect((self.ip,self.port))
        pass

    def closeSocket(self):
        """Closes socket connection"""
        self.socket.close()
        pass

    def sendMessage(self,message):
        """Encodes message and sends it on socket"""
        encodedMessage = self.encodeMessage(message)
        self.socket.send(encodedMessage)
        pass

    def encodeMessage(self,message):
        """Encodes message adding 4 bytes header"""
        messageLength = len(message) + self.headerBytes +4
        N=0
        encodedMessage = (messageLength).to_bytes(4, byteorder='big') + N.to_bytes(4, byteorder='big') + message.encode('utf-8')
        return encodedMessage
    
    
# Define buffer size for TCP communication
BUFFER_SIZE = 100000
class CAENQuery():
    """ class for handling CAEN queries"""
    def __init__(self, ip='192.168.0.45', port=7000):
        super().__init__()
        self.ip = ip
        self.port = port
        self.message = None
        self.receive = False
        self.running = True

    def run(self):
        """ main method"""
        if not self.message:
            return

        try:
            tcpClass = tcp_util(ip=self.ip, port=self.port)
            tcpClass.sendMessage(self.message)
            if self.receive:
                data = b''
                while(True) :
                    try:
                        chunk = tcpClass.socket.recv(BUFFER_SIZE)
                        if not chunk:
                            break
                        data+=chunk
                    except:
                        break
                data=data[8:]
        #        print(data[-10:])
                data=data.decode("utf-8")
            
                parsedData = {}
                for token in data.split(','):
                    if token.startswith('caen'):
                        key, value = token.split(":")
                        value = float(value)
                        parsedData[key] = value
                        
                # clear the message
                self.message = None
            
                tcpClass.closeSocket()
                return parsedData
            else:
                self.message = None
                tcpClass.closeSocket()
                return 
            
            
        except Exception as e:
            raise RuntimeError(f"Error in CAENQuery: {e}")
        
    def sendMessage(self, message, receive=False):
        """Send message to CAEN"""
        self.message = message
        self.receive = receive
        return self.run()
    

def getInfluxQueryAPI(token_location="~/private/influx.sct", force_new=False): 
    """Gets a cached InfluxDB query API client.""" 
    global _influx_query_api 
    if not INFLUX_AVAILABLE: 
        return None 
        
    if _influx_query_api is None or force_new: 
        try: 
            token_path = os.path.expanduser(token_location) 
            if not os.path.exists(token_path): 
                 print(f"Warning: InfluxDB token file not found at {token_path}") 
                 return None 
            token = open(token_path).read().strip() 
            # TODO: Make URL and token path configurable if needed
            client = InfluxDBClient(url="http://cmslabserver:8086/", token=token) 
            _influx_query_api = client.query_api() 
            print("InfluxDB connection established.") 
        except Exception as e: 
            print(f"Warning: Failed to connect to InfluxDB - {e}") 
            _influx_query_api = None 
            
    return _influx_query_api


def get_latest_sensor_value(timestamp, sensor_field, org="pisaoutertracker", bucket="sensor_data", measurement="mqtt_consumer", lookback_window=timedelta(seconds=90), max_retries=3):
    """Fetches the latest sensor value from InfluxDB before a given timestamp.
    
    Note: Default lookback window is 90 seconds because sensors typically update every 60 seconds.
    """
    query_api = getInfluxQueryAPI()
    if query_api is None:
        return None

    # Format timestamps properly with quotes for Flux query
    start_window = (timestamp - lookback_window).isoformat("T") + "Z"
    stop_window = timestamp.isoformat("T") + "Z"

    sensor_field = "/fnalbox/full/"  + sensor_field
    topic, sensorName = sensor_field.rsplit("/",1)
    query = f'''
            from(bucket: "{bucket}")
                |> range(start: {start_window}, stop: {stop_window})
                |> filter(fn: (r) => r["_measurement"] == "{measurement}")
                |> filter(fn: (r) => r["topic"] == "{topic}")
                |> filter(fn: (r) => r["_field"] == "{sensorName}")
                |> last()
            '''
    
    # Retry logic to handle potential connection/rate limit issues
    for attempt in range(max_retries):
        try:
            # Small delay between retries to avoid rate limiting
            if attempt > 0:
                time.sleep(0.5)
                print(f"  Retry attempt {attempt + 1}/{max_retries}")
            
            tables = query_api.query(query, org=org)
            
            # Debug: Show what tables were returned
         
            values = []
            for table in tables:
                for record in table.records:
                    value = record.get_value()
                    values.append(value)
            
            
            if values:
                # Return the single latest value found
                return values[0]
            else:
                print(f"Warning: No data found for sensor '{sensor_field}' in the last {lookback_window.total_seconds()}s before {timestamp}")
                return None
                
        except Exception as e:
            print(f"Warning: Error querying InfluxDB for sensor '{sensor_field}' (attempt {attempt + 1}/{max_retries}) - {e}")
            if attempt == max_retries - 1:
                import traceback
                traceback.print_exc()
                return None
            continue
    
    return None
    
# Define scan types
SCAN_CONFIGS = {
    'quick_test': [{'max_voltage': 30, 'step': 10}],
    'before_encapsulation': [{'max_voltage': 350, 'step': 10}],
    'after_encapsulation': [{'max_voltage': 200, 'step': 10}, {'max_voltage': 800, 'step': 20}]
}

def handle_interactive_process(command, timeout=60):
    # Force unbuffered output in subprocess
    # env = os.environ.copy()
    # env['PYTHONUNBUFFERED'] = '1'
    
    process = subprocess.Popen(
        command,
        shell=True,
        executable='/bin/bash',
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        universal_newlines=True,
        # bufsize=1,  # Line buffering
        # env=env
    )
    
    start_time = time.time()
    output_buffer = ""
    
    while True:
        if process.poll() is not None:
            print("Process ended with code:", process.returncode)
            break
            
        if time.time() - start_time > timeout:
            process.kill()
            print("Process timed out")
            return -1
            
        reads = [process.stdout, process.stderr]
        ret = select.select(reads, [], [], 0.1)[0]
        
        for pipe in ret:
            char = pipe.read(1)
            if char:
                output_buffer += char
                print(char, end='', flush=True)  # Debug: show real-time output
                
                # if char == '\n':
                #     # Process complete line
                #     print(output_buffer)  # Debug
                #     output_buffer = ""
                    
                # Check for auth prompt at end of buffer 
                # NOTE: Not working as expected, we rely on .session.cache 
                # if output_buffer.rstrip().endswith(('Username: ', 'Password: ', 'login:')):
                #     print("\nDEBUG: Auth prompt detected:", output_buffer)  # Debug
                #     response = input("") + "\n"
                #     process.stdin.write(response)
                #     process.stdin.flush()
                #     output_buffer = ""
    
    return process.returncode

class IVCurveMeasurement:
    def __init__(self, channels, voltage_steps, delay=5.0, voltage_threshold=0.5, voltage_threshold_time=0.5, voltage_threshold_retries=20, settling_time=1.0, final_voltage=600):
        self.channels = channels
        self.voltage_steps = voltage_steps
        self.delay = delay
        self.voltage_threshold = voltage_threshold
        self.voltage_threshold_time = voltage_threshold_time
        self.voltage_threshold_retries = voltage_threshold_retries
        self.settling_time = settling_time
        self.measurements = {ch: [] for ch in channels}
        self.max_data_retries = 10  # Add max retries for incomplete data
        self.final_voltage = final_voltage
        
    def get_caen_data(self, caen_conn=None):
        """Get data from CAEN with retry logic for incomplete data"""
        if not caen_conn:
            raise ValueError("caen connection is required to get CAEN data")
        for attempt in range(self.max_data_retries):
            try:
                message = 'GetStatus,PowerSupplyId:caen'
                data_str = caen_conn.sendMessage(message, receive=True)
                # print(f"Attempt {attempt}, Message sent", message)

                if data_str is None:
                    print(f"Attempt {attempt + 1}: Failed to receive data, retrying...")
                    time.sleep(1)
                    continue
                
                if (data_str != None) & (len(data_str) > 0) & (type(data_str) == dict):
                    valid_data = True
                    parsed_data = data_str
                

                # # Verify data integrity
                # parsed_data = {}
                # valid_data = True

                # for token in data_str.split(','):
                #     if token.startswith('caen'):
                #         if ":" not in token:
                #             print(f"Invalid token in attempt {attempt + 1}: {token}")
                #             valid_data = False
                #             break
                #         key, value = token.split(":")
                #         try:
                #             parsed_data[key] = float(value)
                #         except ValueError:
                #             print(f"Invalid value in attempt {attempt + 1}: {token}")
                #             valid_data = False
                #             break

                if valid_data and len(parsed_data) > 0:
                    return parsed_data

                print(f"Attempt {attempt + 1}: Received invalid or incomplete data, retrying...")
                time.sleep(1)  # Wait before retry

            except (socket.error, RuntimeError, ConnectionRefusedError) as e:
                 print(f"Attempt {attempt + 1}: Communication error - {e}, retrying...")
                 continue


        raise RuntimeError("Failed to get valid data from CAEN after maximum retries")
    
    def verify_voltage(self, target_voltage, caen_conn=None):
        attempt = 0
        if not caen_conn:
            raise ValueError("TCP connection is required to verify voltage")
        
        while attempt < self.voltage_threshold_retries:
            try:
                parsed_data = self.get_caen_data(caen_conn=caen_conn)
                current_voltage = parsed_data[f'caen_{self.channel}_Voltage']
                # print(f"Current voltage: {current_voltage}V")
                if abs(current_voltage - target_voltage) <= self.voltage_threshold:
                    print(f"Voltage reached target value {target_voltage} V within threshold, settling...")
                    time.sleep(self.settling_time)  # Wait for settling time
                    return True
                
                time.sleep(self.voltage_threshold_time)
                attempt += 1
            except Exception as e:
                print(f"Error reading voltage: {e}")
                attempt += 1
                continue
            
        return False

    def verify_all_voltages(self, target_voltage, caen_conn=None):
        if not caen_conn:
            raise ValueError("TCP connection required")
        for attempt in range(self.voltage_threshold_retries):
            try:
                parsed_data = self.get_caen_data(caen_conn=caen_conn)
                all_good = True
                for ch in self.channels:
                    current_voltage = parsed_data[f'caen_{ch}_Voltage']
                    if abs(current_voltage - target_voltage) > self.voltage_threshold:
                        print(f"Channel {ch} voltage {current_voltage} V not within threshold of target {target_voltage} V")
                        all_good = False
                        break
                if all_good:
                    print(f"All voltages reached target {target_voltage} V within threshold, settling...")
                    time.sleep(self.settling_time)
                    return True
                time.sleep(self.voltage_threshold_time)
            except Exception as e:
                print(f"Error reading voltages: {e}")
                continue
        return False

    def calibrate_current_at_zero_voltage(self, caen_conn=None):
        calibrations={}
        if not caen_conn:
            raise ValueError("caen connection is required for calibration")
        #set voltage to zero for all channels
        for ch in self.channels:
            caen_conn.sendMessage(f'SetVoltage,PowerSupplyId:caen,ChannelId:{ch},Voltage:0')
            time.sleep(0.2) # Short delay between channel on commands
        time.sleep(1) # Wait for voltages to stabilize
        #verify that voltage is near zero
        for attempt in range(self.voltage_threshold_retries):
            try:
                parsed_data = self.get_caen_data(caen_conn=caen_conn)
                for ch in self.channels:
                    current_voltage = parsed_data[f'caen_{ch}_Voltage']
                    if abs(current_voltage) < self.voltage_threshold:
                        #we are good to get a calibration point
                        calibrations[ch] = parsed_data[f'caen_{ch}_Current']
                if len(calibrations) == len(self.channels):
                    print("Calibration at zero voltage successful:", calibrations)
                    return calibrations
                time.sleep(self.voltage_threshold_time)
            except Exception as e:
                print(f"Error during calibration attempt {attempt + 1}: {e}")
                continue
        print("Calibrated only for ", len(calibrations), " out of ", len(self.channels), " channels:\n", calibrations)
        return calibrations

    def measure_curve(self):
        conn = CAENQuery(ip='192.168.0.45', port=7000)

        try:
            # turn on all channels
            for ch in self.channels:
                print(f"Turning on channel {ch}")
                              
                conn.sendMessage(f'SetVoltage,PowerSupplyId:caen,ChannelId:{ch},Voltage:0')
                time.sleep(0.3) # Short delay between channel on commands
                conn.sendMessage(f'TurnOn,PowerSupplyId:caen,ChannelId:{ch}')
                time.sleep(0.5) # Short delay between channel on commands
                print(f"Channel {ch} turned on.")
            print("All channels turned on.")
            time.sleep(1) # Short delay after turning on
            if self.verify_all_voltages(0, caen_conn=conn):
               print("Zero volts calibration values") 

            zero_calibrations = self.calibrate_current_at_zero_voltage(caen_conn=conn)
            print("Zero voltage current calibrations:", zero_calibrations)
            

            for voltage in self.voltage_steps:
                print(f"Setting voltage to {voltage} V for all channels")
                for ch in self.channels:
                    conn.sendMessage(f'SetVoltage,PowerSupplyId:caen,ChannelId:{ch},Voltage:{voltage}')
                    time.sleep(0.3) # Short delay between channel on commands
                    print(f"Set voltage to {voltage} V on {ch}.")

                time.sleep(self.delay)  # Wait for voltage to stabilize

                # Verify all voltages are within threshold
                if not self.verify_all_voltages(voltage, caen_conn=conn):
                    print(f"Warning: Some channels did not reach target voltage {voltage}V within threshold")
                    continue

                try:
                    parsed_data = self.get_caen_data(caen_conn=conn)
                    # --- Get Temp/Humidity Data --- 
                    now = datetime.utcnow()
                    print(f"Fetching temperature and humidity data at {now}")
                    
                    # Attempt to get temperature (replace 'Temp0' if needed)
                    temp_value = get_latest_sensor_value(now, sensor_field="Temp0")
                    # Attempt to get humidity (replace '/ble/Sensor-2' if needed)
                    humidity_value = get_latest_sensor_value(now, sensor_field="Humidity")
                    
                    # Use default values if InfluxDB query failed or returned no data
                    temperature = temp_value if temp_value is not None else 25.0
                    humidity = humidity_value if humidity_value is not None else 50.0
                    
                    if temp_value is None:
                        print("Warning: Using default temperature (25.0 C)")
                    if humidity_value is None:
                         print("Warning: Using default humidity (50.0 %)")
                    # --- End Get Temp/Humidity Data --- section

                    for ch in self.channels:
                        measurement = {
                            'Voltage': -parsed_data[f'caen_{ch}_Voltage'], # NOTE: Negative voltage for IV curve
                            'Current': -(parsed_data[f'caen_{ch}_Current'] - zero_calibrations.get(ch, 0)) * 1e3, # Convert to nA, set negative for IV curve
                            'Temperature': temperature, # Modified: Use fetched or default value
                            'Relative Humidity': humidity, # Modified: Use fetched or default value
                            'Timestamp': now.strftime('%Y-%m-%d %H:%M:%S') # Modified: Use consistent timestamp
                        }
                        self.measurements[ch].append(measurement)
                        print(f"Measured for {ch}: V={measurement['Voltage']:.2f} V, I={measurement['Current']:.3f} nA, T={measurement['Temperature']:.1f} C, RH={measurement['Relative Humidity']:.3f} %")
                except Exception as e:
                    print(f"Error during measurement at {voltage}V: {e}")
                    continue

        finally:
            # Turn off all channels
            for ch in self.channels:
                try:
                    print(f"Turning off channel {ch}")
                    conn.sendMessage(f'TurnOff,PowerSupplyId:caen,ChannelId:{ch}')
                    time.sleep(0.3) # Short delay between channel off commands
                    print(f"Channel {ch} turned off.")
                except (socket.error, RuntimeError) as e:
                    print(f"Error turning off channel {ch}: {e}")

            # Set final voltage for all channels
            for ch in self.channels:
                try:
                    print(f"Setting final voltage to {self.final_voltage} V on channel {ch}")
                    conn.sendMessage(f'SetVoltage,PowerSupplyId:caen,ChannelId:{ch},Voltage:{self.final_voltage}')
                    time.sleep(0.3) # Short delay between channel commands
                    print(f"Final voltage set to {self.final_voltage} V on {ch}.")
                except (socket.error, RuntimeError) as e:
                    print(f"Error setting final voltage on channel {ch}: {e}")


    def save_to_csv_for_module(self, channel, module_name, measurements_list, output_path, run_info):
        """Save measurements to CSV file in the required format"""
        target_file = output_path
        # Create output directory if it doesn't exist
        os.makedirs(os.path.dirname(target_file), exist_ok=True)
        
        if measurements_list: # avoid division by zero
            mean_temp = sum(float(f"{m['Temperature']:.3f}") for m in measurements_list) / len(measurements_list)
            mean_rh = sum(float(f"{m['Relative Humidity']:.3f}") for m in measurements_list) / len(measurements_list)
        else:
            mean_temp = -999
            mean_rh = -999
        
        # set the RunType name, can either be mod_burnin_warm or mod_burnin_cold if mean temp is above or below -15C
        # note: "inc_*" is for incomplete (https://cern.sharepoint.com/sites/Tracker-Upgrade/DataBase/SitePages/DB-Data-Upload.aspx) 
        if mean_temp > -15:
            run_info['Run_type'] = 'mod_burnin_warm'
        else:
            run_info['Run_type'] = 'mod_burnin_cold'
        
        with open(target_file, 'w') as f:
            # Write header information
            f.write('#NameLabel,' + module_name + "\n")
            f.write('#Date,' + datetime.now().strftime('%Y-%m-%d %H:%M:%S') + "\n")
            f.write("#Comment," + run_info.get('Comment', 'IV curve measurement') + "\n")
            f.write("#Location," + run_info.get('Location', 'TEST_LOCATION') + "\n")
            f.write("#Inserter," + run_info.get('Operator', 'TEST_OPERATOR') + "\n")
            f.write("#RunType," + run_info.get('Run_type', 'IV_CURVE') + "\n")
            f.write("\n")
            
            # Write temperature summary
            f.write("STATION, AV_TEMP_DEGC, AV_RH_PRCNT\n")
            f.write(f"{run_info.get('Station_Name', 'TEST_STATION')},{mean_temp},{mean_rh}\n\n")
            
            # Write measurement data
            f.write("VOLTS, CURRNT_NAMP, TEMP_DEGC, RH_PRCNT, TIME\n")
            for point in measurements_list:
                f.write(f"{point['Voltage']},{point['Current']},{point['Temperature']:.3f},"
                       f"{point['Relative Humidity']:.3f},{point['Timestamp']}\n")

        return target_file

def get_default_filename(channel, module_name, scan_type):
    timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
    return f"IV_curve_{channel}_{module_name}_{scan_type}_{timestamp}.csv"

def measure_and_upload(
    channels,
    module_names,
    scan_type,
    delay=5.0,
    voltage_threshold=0.5,
    voltage_threshold_time=0.5,
    voltage_threshold_retries=20,
    settling_time=1.0,
    output_file=None,
    output_dir='./IVdata',
    session='session0',
    upload=False,
    store_locally=False,
    final_voltage=600
):
    """
    Measure IV curve and optionally upload to database
    Returns: exit_code
    """
    if len(channels) != len(module_names):
        raise ValueError("Number of channels must match number of module names")
    
    # Generate voltage steps based on scan type
    scan_config = SCAN_CONFIGS[scan_type]
    
    voltage_steps = []
    current_v = 0
    for region in scan_config:
        step = region['step']
        max_v = region['max_voltage']
        # arange stop is exclusive, so add step * 0.5
        # start from current_v (if 0) or current_v + step
        start_v = current_v if current_v == 0 else current_v + step
        if start_v <= max_v:
            steps = np.arange(start_v, max_v + step * 0.5, step)
            voltage_steps.extend(steps)
        current_v = max_v
    
    voltage_steps = np.array(voltage_steps)
    
    # Configure measurement
    iv_curve = IVCurveMeasurement(
        channels=channels,
        voltage_steps=voltage_steps,
        delay=delay,
        voltage_threshold=voltage_threshold,
        voltage_threshold_time=voltage_threshold_time,
        voltage_threshold_retries=voltage_threshold_retries,
        settling_time=settling_time,
        final_voltage=final_voltage
    )
    
    # Perform measurement
    iv_curve.measure_curve()
    
    # Prepare run_info
    run_info = {
        "Comment": f"{scan_type} measurement",
        "Location": "Pisa",
        "Operator": os.getenv('USER', 'TEST_USER'),
        "Run_type": "IV_TEST",
        "Station_Name": "cleanroom"
    }
    
    # For each module, save file and upload
    for ch, mn in zip(channels, module_names):
        measurements_for_module = iv_curve.measurements[ch]
        if not measurements_for_module:
            print(f"No measurements for {mn}, skipping")
            continue
        
        final_output_file = get_default_filename(ch, mn, scan_type)
        final_output_path = os.path.join(output_dir, final_output_file)
        
        with tempfile.NamedTemporaryFile(mode='w', suffix='.csv', delete=False) as tmp_file:
            output_path = tmp_file.name
        
        saved_file = iv_curve.save_to_csv_for_module(ch, mn, measurements_for_module, output_path, run_info)
        
        if store_locally:
            os.makedirs(output_dir, exist_ok=True)
            with open(saved_file, 'r') as src, open(final_output_path, 'w') as dst:
                dst.write(src.read())
            print(f"Measurements for {mn} saved to: {final_output_path}")
        
        # Prepare document for this module
        document = {
            "nameLabel": mn,
            "date": datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
            "comment": run_info.get('Comment', 'IV curve measurement'),
            "location": run_info.get('Location', 'TEST_LOCATION'),
            "inserter": run_info.get('Operator', 'TEST_OPERATOR'),
            "runType": run_info.get('Run_type', 'IV_CURVE'),
            "station": run_info.get('Station_Name', 'TEST_STATION'),
            "averageTemperature": sum(m['Temperature'] for m in measurements_for_module) / len(measurements_for_module) if measurements_for_module else -999,
            "averageHumidity": sum(m['Relative Humidity'] for m in measurements_for_module) / len(measurements_for_module) if measurements_for_module else -999,
            "sessionName": session,
            "IVScanId": f"{ch}_{mn}_{scan_type}_{datetime.now().strftime('%Y%m%d_%H%M%S')}",
            "data": {
                "VOLTS": [m['Voltage'] for m in measurements_for_module],
                "CURRNT_NAMP": [m['Current'] for m in measurements_for_module],
                "TEMP_DEGC": [float(f"{m['Temperature']:.3f}") for m in measurements_for_module],
                "RH_PRCNT": [float(f"{m['Relative Humidity']:.3f}") for m in measurements_for_module],
                "TIME": [m['Timestamp'] for m in measurements_for_module]
            }
        }
        
        # Upload to local db
        response = requests.post(f"{API_URL}/iv_scans", json=document)
        print(f"Upload for {mn} to local db: {response.status_code} - {response.text}")
        
        if upload:
            print(f"Uploading {mn} to central database...")
            upload_command = f"source py4dbupload/bin/setup.sh && python3 ./py4dbupload/run/uploadOTModuleIV.py --upload --store --data={saved_file}"
            returncode = handle_interactive_process(upload_command)
            if returncode != 0:
                print(f"WARNING!! Upload to Central DB failed for {mn}")
    
    return 0

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description='IV Curve Measurement Script')
    parser.add_argument('--channels', type=str, required=True, help='Channel IDs (comma separated, e.g., HV005,HV006)')
    parser.add_argument('--module-names', type=str, required=True, help='Module names (comma separated, e.g., MOD1,MOD2)')
    parser.add_argument('--scan-type', type=str, choices=SCAN_CONFIGS.keys(), required=True,
                      help='Type of scan to perform')
    parser.add_argument('--delay', type=float, default=5.0,
                      help='Delay between measurements (default: 5.0s)')
    parser.add_argument('--voltage-threshold', type=float, default=0.5,
                      help='Voltage verification threshold (default: 0.5V)')
    parser.add_argument('--voltage-threshold-time', type=float, default=0.5,
                        help='Time between voltage threshold checks (default: 0.5s)')
    parser.add_argument('--voltage-threshold-retries', type=int, default=20,
                        help='Number of retries for voltage threshold check (default: 20)')
    parser.add_argument('--settling-time', type=float, default=1.0,
                      help='Settling time after reaching target voltage (default: 1.0s)')
    parser.add_argument('--output-file', type=str,
                      help='Output file path (default: auto-generated)')
    parser.add_argument('--output-dir', type=str, default='./IVdata',
                      help='Output directory (default: /IVdata in current directory)')
    parser.add_argument('--session', type=str, default='session0', help='Session name (default: session0)') 
    parser.add_argument('--upload', action='store_true', help='Upload to central database')
    parser.add_argument('--store-locally', action='store_true', help='Store the CSV file locally')
    parser.add_argument('--final-voltage', type=float, default=600,
                      help='Final voltage to set before turning off (default: 600V)')

    args = parser.parse_args()
    
    channels = [ch.strip() for ch in args.channels.split(',')]
    module_names = [mn.strip() for mn in args.module_names.split(',')]
    if len(channels) != len(module_names):
        print("Error: Number of channels must equal number of module names")
        sys.exit(1)
    
    exit_code = measure_and_upload(
        channels=channels,
        module_names=module_names,
        scan_type=args.scan_type,
        delay=args.delay,
        voltage_threshold=args.voltage_threshold,
        voltage_threshold_time=args.voltage_threshold_time,
        voltage_threshold_retries=args.voltage_threshold_retries,
        settling_time=args.settling_time,
        output_file=args.output_file,
        output_dir=args.output_dir,
        session=args.session,
        upload=args.upload,
        store_locally=args.store_locally,
        final_voltage=args.final_voltage
    )
    
    print(f"Script finished with exit code: {exit_code}")
    sys.exit(exit_code)
