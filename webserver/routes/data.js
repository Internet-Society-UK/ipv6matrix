/*
 * Data API
 */

//require
var mysql = require("mysql"),
  _ = require("lodash");
const { buildSummary } = require("../queries");

var data = {};

//route map
module.exports = function (app) {
  app.map({
    "/:format(data|json|xml|html|csv)": {
      "/hosts": {
        "/group-:group(tld|country|type)": {
          "/country-:country": {
            get: data.v6hosts,
          },
          "/?": {
            get: data.v6hosts,
          },
        },
        "/?": {
          get: data.v6hosts,
        },
      },
      "/domains": {
        "/group-:group(tld|country|type)": {
          "/country-:country": {
            get: data.v6domains,
          },
          "/?": {
            get: data.v6domains,
          },
        },
        "/?": {
          get: data.v6domains,
        },
      },
      "/reach": {
        "/group-:group(tld|country|service)": {
          "/country-:country": {
            get: data.reach,
          },
          "/?": {
            get: data.reach,
          },
        },
        "/?": {
          get: data.reach,
        },
      },
      "/dualstack": {
        "/group-:group(tld|country|type)": {
          "/country-:country": {
            get: data.dualstack,
          },
          "/?": {
            get: data.dualstack,
          },
        },
        "/?": {
          get: data.dualstack,
        },
      },
      "/ping": {
        "/group-:group(tld|country|type)": {
          "/country-:country": {
            get: data.ping,
          },
          "/?": {
            get: data.ping,
          },
        },
        "/?": {
          get: data.ping,
        },
      },
      "/path": {
        "/group-:group(tld|country|type)": {
          "/country-:country": {
            get: data.path,
          },
          "/?": {
            get: data.path,
          },
        },
        "/?": {
          get: data.path,
        },
      },
      "/domain": {
        "/search-:search": {
          "/?": {
            get: data.search,
          },
        },
      },
      "/domain-:domain": {
        "/?": {
          get: data.domain,
        },
      },
      "/country-:country": {
        "/?": {
          get: data.country,
        },
      },
      "*": {
        get: data.error,
      },
    },
  });
};

//data queries
function summary(name) {
  return function (req, res) {
    let query;
    try {
      query = buildSummary(name, req.params, req.query);
    } catch (error) {
      if (error.status !== 400) throw error;
      res.status(400);
      return data.render(req, res, [{ error: error.message }]);
    }
    return data.renderQuery(req, res, query.text, query.values, ["date"]);
  };
}

data.v6hosts = summary("hosts");
data.v6domains = summary("domains");
data.reach = summary("reach");
data.dualstack = summary("dualstack");
data.ping = summary("ping");
data.path = summary("path");

data.search = function (req, res) {
  return data.renderQuery(req, res,
    "SELECT DISTINCT domain FROM Domains WHERE domain LIKE ? ORDER BY domain LIMIT 20",
    [req.params.search + "%"]);
};

data.domain = function (req, res) {
  return data.renderQuery(req, res,
    "SELECT * FROM Domains WHERE domain = ? ORDER BY date",
    [req.params.domain], ["date", "domain"]);
};

data.country = function (req, res) {
  req.params.group = "country";
  return summary("country")(req, res);
};

data.error = function (req, res) {
  res.status(400);
  data.render(req, res, [
    {
      error: "Invalid URI",
      help: "Check /api for help using the API",
    },
  ]);
};

data.render = function (req, res, result, nest) {
  if (!result || !result.length) {
    res.status(400);
    result = [
      {
        error: "Empty query",
        help: "Check /api for help using the API",
      },
    ];
  }

  var renderFormats = {
    json: function () {
      data.renderJSON(req, res, result, nest);
    },
    xml: function () {
      data.renderXML(req, res, result);
    },
    html: function () {
      data.renderHTML(req, res, result);
    },
    text: function () {
      data.renderCSV(req, res, result);
    },
    csv: function () {
      data.renderCSV(req, res, result);
    },
  };
  if (req.params.format !== "data") {
    //format specified in URI subdomain
    renderFormats[req.params.format]();
  } else {
    //format implied by header content-type
    res.format(renderFormats);
  }
};

data.renderJSON = function (req, res, result, nest) {
  if (!nest || !result || !result.length) {
    if (_.size(result[0]) === 1 && !Object.hasOwn(result[0], "error")) {
      //Just return a list if the result is only one column
      res.json(_.map(result, _.keys(result[0])[0]));
      return;
    }
    res.json(result);
    return;
  }

  if (req.params.group) nest.push(req.params.group);

  //Created nested json structure
  function nestedInsert(obj, columns, c, row) {
    var key = row[columns[c]];
    if (c < columns.length - 1) {
      if (!Object.hasOwn(obj, key)) obj[key] = Object.create(null);
      nestedInsert(obj[key], columns, ++c, row);
    } else {
      obj[key] = _.omit(row, columns);
    }
  }
  var nested = Object.create(null);
  for (var i = 0; i < result.length; i++) {
    nestedInsert(nested, nest, 0, result[i]);
  }
  res.json(nested);
};

data.renderXML = function (req, res, result) {
  res.render("data.xml.pug", { json: result });
};

data.renderHTML = function (req, res, result) {
  res.render("data.html.pug", { json: result });
};

data.renderCSV = function (req, res, result) {
  var columns = _.keys(result[0]);
  var out = columns.join(",") + "\n";
  for (var i = 0; i < result.length; i++) {
    out += _.values(result[i]).join(",") + "\n";
  }
  res.send(out);
};

//configure
var dbConfig = require("../config/dbConfig.json");

var pool = mysql.createPool(dbConfig);

// Release connections after the query completes; return safe request errors.
const createQueryRenderer = require("../database");
data.renderQuery = createQueryRenderer(pool, data.render);
