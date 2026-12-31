"""The owner-requested catalogue, preserved separately from execution dispatch."""

REQUESTED_CATALOGUE = {
    'Excel': """**Mathematical Functions**
SUM, PRODUCT, ABS, ROUND, ROUNDUP, ROUNDDOWN, MOD, POWER, SQRT, INT, TRUNC, CEILING, FLOOR, SUMPRODUCT.

**Statistical Functions**
AVERAGE, MEDIAN, MODE, MIN, MAX, STDEV.S, STDEV.P, VAR.S, VAR.P, PERCENTILE, QUARTILE, CORREL, LARGE, SMALL, RANK.

**Counting Functions**
COUNT, COUNTA, COUNTBLANK, COUNTIF, COUNTIFS, distinct count.

**Conditional Aggregation**
SUMIF, SUMIFS, AVERAGEIF, AVERAGEIFS, MAXIFS, MINIFS.

**Logical Functions**
IF, IFS, AND, OR, NOT, XOR, SWITCH, IFERROR, IFNA.

**Lookup and Reference**
XLOOKUP, VLOOKUP, HLOOKUP, LOOKUP, INDEX, MATCH, XMATCH, OFFSET, INDIRECT.

**Text Functions**
LEFT, RIGHT, MID, LEN, TRIM, CLEAN, UPPER, LOWER, PROPER, CONCAT, CONCATENATE, TEXTJOIN, FIND, SEARCH, SUBSTITUTE, REPLACE, EXACT, TEXTSPLIT.

**Date and Time**
TODAY, NOW, DATE, YEAR, MONTH, DAY, HOUR, MINUTE, SECOND, DATEDIF, EDATE, EOMONTH, NETWORKDAYS, WORKDAY, WEEKDAY, WEEKNUM.

**Dynamic Arrays**
FILTER, SORT, SORTBY, UNIQUE, SEQUENCE, TRANSPOSE, TAKE, DROP, CHOOSECOLS, CHOOSEROWS, VSTACK, HSTACK.

**Information Functions**
ISNUMBER, ISTEXT, ISBLANK, ISERROR, ISNA, ISLOGICAL, ISEVEN, ISODD.

**Financial Functions**
PMT, PV, FV, NPV, IRR, XNPV, XIRR, RATE, NPER.

**Advanced Functions**
LET, LAMBDA, BYROW, BYCOL, MAP, REDUCE, SCAN.""",

    'SQL': """**Query Fundamentals**
SELECT, DISTINCT, WHERE, ORDER BY, LIMIT, TOP, OFFSET.

**Aggregation**
SUM, COUNT, AVG, MIN, MAX, GROUP BY, HAVING, COUNT DISTINCT.

**Joins**
INNER, LEFT, RIGHT, FULL OUTER, CROSS and SELF joins.

**Set Operations**
UNION, UNION ALL, INTERSECT, EXCEPT.

**Filtering**
IN, NOT IN, BETWEEN, LIKE, EXISTS, IS NULL, IS NOT NULL, AND, OR, NOT.

**Conditional Expressions**
CASE WHEN, COALESCE, NULLIF.

**Text Functions**
CONCAT, TRIM, LTRIM, RTRIM, UPPER, LOWER, SUBSTRING, LENGTH, REPLACE.

**Mathematical Functions**
ABS, ROUND, CEILING, FLOOR, MOD, POWER, SQRT.

**Date and Time**
Date extraction, date difference, date addition, date truncation and current date/time.

**Window Functions**
ROW_NUMBER, RANK, DENSE_RANK, NTILE, LAG, LEAD, FIRST_VALUE, LAST_VALUE, running totals and moving averages.

**Subqueries**
Scalar, correlated, nested and EXISTS subqueries.

**Common Table Expressions**
Standard and recursive CTEs.

**Data Transformation**
CAST, CONVERT, PIVOT, UNPIVOT.

**Advanced Analytics**
Cohort analysis, retention, period growth, contribution analysis and cumulative distributions.

Identify supported SQL dialect semantics accurately.""",

    'Python': """**Data Selection**
loc, iloc, query, filtering and column selection.

**Mathematical Operations**
sum, prod, abs, round, power, sqrt.

**Statistical Operations**
mean, median, mode, std, var, quantile, corr, cov, describe.

**Counting and Profiling**
count, nunique, value_counts, missing-value counts.

**Grouping and Aggregation**
groupby, agg, transform and grouped filtering.

**Cleaning and Transformation**
dropna, fillna, drop_duplicates, replace, astype.

**Text Operations**
strip, lower, upper, title, split, contains, replace, extract, slice.

**Conditional Operations**
np.where, np.select, map and conditional assignment.

**Integration**
merge, join, concat.

**Reshaping**
pivot, pivot_table, melt, stack, unstack, explode.

**Date and Time**
to_datetime, date extraction, date differences, resample.

**Window and Sequential Operations**
rolling, expanding, shift, diff, rank, cumsum, cumprod.

**Advanced Analytics**
Correlation, regression, clustering, anomaly detection, forecasting and model evaluation.""",

    'Power Query': """**Table Selection and Filtering**
Table.SelectRows, Table.SelectColumns, Table.RemoveColumns, Table.Sort.

**Data Cleaning**
Duplicate removal, replacement, error handling and null handling.

**Type Conversion**
Table.TransformColumnTypes, Number.From, Text.From, Date.From.

**Text Functions**
Text.Trim, Text.Clean, Text.Upper, Text.Lower, Text.Start, Text.End, Text.Middle, Text.Combine, Text.Split.

**Number Functions**
Number.Abs, Number.Round, Number.Power, Number.Sqrt.

**List Aggregation**
List.Sum, List.Average, List.Min, List.Max, List.Median, List.Count.

**Grouping**
Table.Group.

**Integration**
Table.Join, Table.NestedJoin, Table.Combine and table expansion.

**Conditional and Custom Columns**
if then else, Table.AddColumn.

**Reshaping**
Table.Pivot, Table.Unpivot, transpose and split columns.

**Date and Duration**
Date.Year, Date.Month, Date.Day, Date.AddDays, Date.AddMonths, Duration.Days.

**Advanced M**
Parameters, reusable functions, List.Transform and List.Accumulate.""",

    'Power BI / DAX': """Provide DAX and Power Query as distinct technology-specific modes.

Reuse the supported Power Query M execution capability.

**DAX Mathematical Functions**
SUM, SUMX, PRODUCT, PRODUCTX, DIVIDE, ABS, ROUND.

**Statistical Functions**
AVERAGE, AVERAGEX, MEDIAN, MEDIANX, MIN, MAX, MINX, MAXX, STDEV variants.

**Counting Functions**
COUNT, COUNTA, COUNTROWS, COUNTBLANK, DISTINCTCOUNT, COUNTX.

**Logical Functions**
IF, SWITCH, AND, OR, NOT, IFERROR.

**Filter Context**
CALCULATE, CALCULATETABLE, FILTER, ALL, ALLEXCEPT, ALLSELECTED, REMOVEFILTERS, KEEPFILTERS.

**Relationship Functions**
RELATED, RELATEDTABLE, LOOKUPVALUE, USERELATIONSHIP, CROSSFILTER, TREATAS.

**Text Functions**
CONCATENATE, CONCATENATEX, LEFT, RIGHT, MID, LEN, TRIM, SUBSTITUTE, FORMAT.

**Date and Time**
DATE, TODAY, NOW, YEAR, MONTH, DAY, DATEDIFF, EDATE, EOMONTH.

**Time Intelligence**
TOTALYTD, TOTALMTD, TOTALQTD, SAMEPERIODLASTYEAR, DATEADD, DATESYTD, PREVIOUSMONTH, PREVIOUSYEAR.

**Ranking**
RANKX, TOPN.

**Table Functions**
VALUES, DISTINCT, SUMMARIZE, SUMMARIZECOLUMNS, ADDCOLUMNS, SELECTCOLUMNS.

**Advanced DAX**
Variables, iterators, measures, calculated columns, calculated tables and context transition.

Do not claim correct DAX filter-context behavior unless implemented and verified.""",

    'Tableau': """**Mathematical Functions**
SUM, ABS, ROUND, CEILING, FLOOR, POWER, SQRT.

**Statistical Functions**
AVG, MEDIAN, MIN, MAX, STDEV, VAR, PERCENTILE, CORR.

**Counting**
COUNT, COUNTD.

**Logical Functions**
IF, ELSEIF, CASE, IIF, AND, OR, NOT, IFNULL, ZN.

**Text Functions**
LEFT, RIGHT, MID, LEN, TRIM, UPPER, LOWER, CONTAINS, SPLIT, REPLACE.

**Date Functions**
DATEPART, DATETRUNC, DATEADD, DATEDIFF, TODAY, NOW.

**Level of Detail Expressions**
FIXED, INCLUDE, EXCLUDE.

**Table Calculations**
RUNNING_SUM, RUNNING_AVG, WINDOW_SUM, WINDOW_AVG, LOOKUP, INDEX, RANK, SIZE.

**Data Integration**
Relationships, joins, unions and blending.

**Analytical Calculations**
Percent of total, difference, percentage difference, moving average and cumulative calculations.

**Advanced Tableau**
Parameters, calculated fields, sets, bins and groups.""",

    'Statistics': """**Descriptive Statistics**
Mean, median, mode, range, minimum and maximum.

**Dispersion**
Variance, standard deviation, IQR, coefficient of variation.

**Distribution Analysis**
Percentiles, quartiles, skewness, kurtosis, frequency distributions.

**Probability Distributions**
Normal, binomial and Poisson.

**Correlation**
Pearson, Spearman and Kendall.

**Parametric Hypothesis Testing**
One-sample, independent and paired t-tests, z-tests, chi-square and ANOVA.

**Non-parametric Testing**
Mann–Whitney U, Wilcoxon and Kruskal–Wallis.

**Confidence Intervals**
Mean, proportion and difference.

**Regression**
Simple linear, multiple linear and logistic regression.

**Time-Series Analysis**
Moving averages, exponential smoothing, trend, seasonality and forecasting.

**Outlier Detection**
Z-score, IQR and MAD.

**Sampling**
Random, stratified and systematic sampling.

**Model Evaluation**
MAE, MSE, RMSE, R-squared, accuracy, precision, recall, F1 and confusion matrix.

Provide appropriate statistical assumptions, required sample sizes, interpretation and limitations.""",

    'PySpark': """**Selection and Filtering**
select, filter, where, distinct, orderBy.

**Aggregation**
groupBy, agg, sum, count, avg, min, max.

**Integration**
join, union, unionByName.

**Column Transformation**
withColumn, cast, when, otherwise.

**Data Cleaning**
dropDuplicates, dropna, fillna, replace.

**Text and Date Functions**
trim, substring, concat, regexp_replace and date operations.

**Window Functions**
rank, dense_rank, row_number, lag, lead and running calculations.

**Advanced Transformation**
pivot, explode, repartition and caching.

**Advanced Analytics**
Applicable MLlib capabilities.

Do not falsely claim distributed Spark execution if no actual Spark runtime is available.""",
}
REQUESTED_CATALOGUE["Power BI / Power Query"] = REQUESTED_CATALOGUE["Power Query"]
