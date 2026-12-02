# Apache

a2enmod proxy  
a2enmod proxy_http  

<VirtualHost *:80>  
	ProxyRequests Off
	ProxyPass / http://localhost:3000/  
	ProxyPassReverse / http://localhost:3000/    
</VirtualHost>  

# Node Server

Use Node.js 22 or 24 with npm 10 or newer. Run as an unprivileged user.
See the root README for existing database migration instructions.

npm ci
npm run start (production) OR npm run dev (local development mode)

# Database

I've added a MySQL dump to create empty tables. ipv6matrix.sql  

Need to create config/dbConfig.json in the form:
 
{  
    "host"     : "localhost",  
    "user"     : "whatever",  
    "password" : "whatever",  
    "database" : "ipv6matrix"  
}  

Run `npm test` for database error and connection lifecycle regression tests.
