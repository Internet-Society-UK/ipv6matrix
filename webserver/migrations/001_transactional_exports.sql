-- Run once against an existing database after backing it up and stopping imports.
-- DDL auto-commits. Check for duplicate logical keys before starting; this
-- migration deliberately fails instead of silently deleting historical rows.
ALTER TABLE Domains ENGINE=InnoDB;
ALTER TABLE DomainPenetration ENGINE=InnoDB;
ALTER TABLE HostData ENGINE=InnoDB;
ALTER TABLE Reachability ENGINE=InnoDB;

ALTER TABLE Domains ADD PRIMARY KEY (date, domain);
ALTER TABLE DomainPenetration ADD PRIMARY KEY (date, country, tld);
ALTER TABLE Reachability ADD PRIMARY KEY (date, country, tld, service);

CREATE TABLE CrawlExports (
    crawl_id varchar(64) NOT NULL,
    tld varchar(64) NOT NULL,
    date date NOT NULL,
    PRIMARY KEY (crawl_id, tld)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
