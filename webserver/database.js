'use strict';

// Keep database failures inside the request, with details only in server logs.
module.exports = function createQueryRenderer(pool, render, logger = console) {
  return function renderQuery(req, res, query, values, nest) {
    pool.getConnection(function (connectionError, connection) {
      if (connectionError) {
        logger.error('Database connection failed', connectionError);
        res.status(503);
        return render(req, res, [{ error: 'Database temporarily unavailable' }]);
      }
      connection.query(query, values, function (queryError, rows) {
        connection.release();
        if (queryError) {
          logger.error('Database query failed', queryError);
          res.status(500);
          return render(req, res, [{ error: 'Unable to retrieve data' }]);
        }
        return render(req, res, rows, nest);
      });
    });
  };
};
