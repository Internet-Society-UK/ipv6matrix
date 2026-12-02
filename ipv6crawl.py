#!python3.7
"""
@idea_by: Olivier Crepin-LeBlond
@author: James Lawrie
"""

from utils import timeStamp, createDualLogger, loadConfigData, loadConfig, create_dns_table, get_or_create_run_id
from engine import runFeatures
from processIP import processIPs
from output import processOutput

import time
import sys
import logging
import globals

import resource
import sqlite3
import os

def collectCrawlData(inFiles, onFeatures, screenLogger, config, conn, onMetrics):
    """Process every input file and include all persisted TLDs in the export."""
    if not inFiles:
        raise ValueError("No input files found; no crawl was started")
    for i, inFile in enumerate(inFiles, start=1):
        screenLogger.info("File # %s out of %s", i, len(inFiles))
        screenLogger.info("Collecting DNS records for %s", inFile[0])
        runFeatures(inFile, onFeatures, screenLogger, config, conn)
        processIPs(conn, config, screenLogger, onMetrics)
    return {row[0] for row in conn.execute("SELECT DISTINCT tld FROM job")}


if __name__ == '__main__':
    
    t = time.time()
    
    #### ======================================
    #### Load the config.props
    #### ======================================     
    config = loadConfig(globals.CONFIG_FILE)

    
    #### ======================================
    #### IN/OUT dirs
    #### ======================================    
    inputDir=os.path.expanduser(config.get("dirs","inputDir"))
    if not os.path.isabs(inputDir):
        inputDir=os.path.abspath(inputDir)   
    if not os.path.exists(inputDir):
        print("inputDir not found %s" %inputDir)
        sys.exit(-1)   
    
    outputDir=os.path.expanduser(config.get("dirs","outputDir"))    
    if not os.path.isabs(outputDir):
        outputDir=os.path.abspath(outputDir)       
    if not os.path.exists(outputDir):
        os.makedirs(outputDir)
  
    #### ======================================
    #### Current Run & Symbolic link  "latest"
    #### ======================================    
    conn = create_dns_table()
    currentRun = get_or_create_run_id(conn, timeStamp())

    screenLogger = createDualLogger(globals.CRAWL_LOG,currentRun,outputDir+'/')
    screenLogger.setLevel(logging.INFO)


    #### ======================================
    #### on FEATURES and METRICS
    #### ======================================    
    (features,metrics, onMetrics,onFeatures) = loadConfigData(config)  
    screenLogger.info("OnFeatures: "+str(onFeatures))
    screenLogger.info("OnMetrics: "+ str(onMetrics))
      
    #### ======================================
    #### FEATURES & Metrics RUN
    #### ======================================
    inFiles = [(os.path.getsize(inputDir+"/"+inFile),inFile.split('.')[0],  inputDir+"/"+inFile) for inFile in os.listdir(inputDir) if os.path.isfile(inputDir+"/"+inFile)]
    inFiles.sort()
    inFiles=[(inFile[1],inFile[2])for inFile in inFiles]
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    nofile_limit = 65535 if hard == resource.RLIM_INFINITY else min(65535, hard)
    resource.setrlimit(resource.RLIMIT_NOFILE, (max(soft, nofile_limit), hard))
    tlds = collectCrawlData(inFiles, onFeatures, screenLogger, config, conn, onMetrics)
    partRunTime = time.time()
    screenLogger.info("Processing output into CSV and MySQL")
    if tlds:
        processOutput(conn, outputDir, currentRun, onFeatures, config, tlds, onMetrics, screenLogger)
    runTime=time.time() - partRunTime
    screenLogger.info("Done, total time: %.2f sec ---" %(runTime, )) 
        
    t = time.time() - t 
    conn.close()
    os.rename("ips.db", f"{outputDir}/ips-{currentRun}.db")
    screenLogger.info("--- Crawling Done : %.2f sec ---", t)        
        
