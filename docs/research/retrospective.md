# DEVELOPING A MACRO-ECONOMIC FORECASTING CAPABILITY FOR GDP and INFLATION
 
## Overview
 
In April 2023, I embarked on a project to use data science and machine learning techniques to forecast inflation for countries in the Latin American and Caribbean region. At this point, my relevant education and experience included my undergraduate courses in probability and statistics, my self-study of macroeconomics and econometrics, and some experience of coding with Python and the pandas library for data wrangling.
 
In the following three years, through a process of trial and error, I implemented statistical and machine learning models, confronted knowledge gaps and methodological issues with respect to machine learning algorithms and econometrics, compounded by the need to bridge the gap between data science and economic theory.
 
This autodidactic endeavor was intensely challenging, involving many sleepless nights debugging and doing data engineering. There were many weeks where I was feeling in the dark, all the while doubting that my latest model or feature engineering would amount to any kind of positive result. However, as may reasonably be expected, the result of the many months I spent in trial and error, as well as learning better software development practices have resulted in the gain of significant skill and experience across the relevant domains.
 
The following is a roughly chronological retrospective of the preceding three years, with a focus on the approaches I took, both right and wrong, the issues and roadblocks that I ran into, and the learnings acquired through it all. I've had to condense much for length and have mostly limited the scope to the methodological issues, although coding problems featured just as heavily and were the bigger headache.
 
## Phase 1: Statistics 101
 
After the pre-requisite setting up of the environment, wrestling with conda and pip, libraries and dependencies, I spent all my time in notebooks trying to implement the basic tutorials that I found online for various models that I read about in tutorials. I built a test harness that could take in data, and test several models on prediction of a single point forecast at the t+1 horizon.
 
After two months, I presented a demo that tested a naïve baseline against a univariate ARDL (Autoregressive Distributed Lag) model, a multivariate ARDL model, a random forest, and a random forest with monthly lags. The harness evaluated them on the Root Mean Squared Error (RMSE) and goodness-of-fit (R²), and checked that the residuals met the criteria for a well-behaved forecast.
 
### Key Lessons
 
A walk-forward validation is more robust than the single 80/20 split most tutorials recommended. Rather than fitting once and testing on one held-out block, walk-forward refits at each step and predicts one period ahead, so each prediction uses only data available at that point — and because it produces many evaluations across a rolling window rather than one, it is a far more reliable estimate of real forecasting performance.
 
In addition, the R² metric was confusing, as I believed it was an unambiguous indicator of positive results. Clearing up this confusion taught me that R² simply measures variance explained. On persistent or trending series it runs high almost automatically — even a naïve model scores well — because it captures correlation with the data's own momentum, not forecasting skill.
 
In conclusion, the correct metrics are the RMSE, along with the diagnostics of residuals. For a good forecast, the RMSE needs to beat a naïve or naïve-seasonal model, while the residuals should follow a normal distribution, have constant variance, and not be autocorrelated (meaning truly random errors).
 
## Phase 2: ARIMA Models
 
Google and Stack Overflow led me to the ARIMA model, the workhorse model for time series forecasting. It has taken me a long time to understand the details and I'm not sure I grasped all of it, but the key takeaways from my very many trials of ARIMA models are as follows:
 
1. ARIMA is a forecasting model that estimates the linear relationship between the target variable (in this case, inflation), and its own previous values and errors. Following along with the name, the variables are:
   a. The AR(p) component - the autoregressive lags p (the values of inflation for usually between 1 and 3 periods back of inflation).
   b. The integrated term - represented by 'd', this term represented the differencing between values at each period (at each period, the value is the value of the target less the value of the target at the previous period, representing a period-to-period change in inflation, instead of the target variable itself). Differencing is done when the series is not stationary, one of the assumptions that the ARIMA makes in fitting the estimation.
   Stationarity refers to the time series having a constant mean and variance throughout its entirety. The ADF and KPSS statistical tests are used to determine stationarity.
   Therefore d is usually 0, representing no differencing because the target series is already stationary. Otherwise d must be 1, representing the differencing to achieve stationarity.
   c. The MA(q) component - this term was hard to understand at first. The moving average is a regression on the forecast errors of the previous q periods, that allows for the identification of sudden movements (shocks) in the time series. If the error in a single period were unusually large, the moving average would capture this movement and the ARIMA estimate would maintain the impact of such a shock on inflation. The best p, d and q may be found by iterating through a specified set using the pmdarima library.
2. The resulting ARIMA (p, d, q) model is then used to predict our out-of-sample set, and do forecasting for the unknown periods. The ARIMA must be evaluated according to the following criteria that ensure that the residuals (errors) are truly random. If the errors are not random, this means that there is temporal information missing that would have informed the predictions. The primary criteria that confirm this are:
   a. There is no autocorrelation between the residuals and their own lags. This is tested by the Ljung-Box statistical test (where the null hypothesis is that the errors are not autocorrelated; a high p-value means we fail to reject it, which is the desired outcome).
   b. The errors follow a normal distribution, with the mean being 0. This is tested by the Jarque-Bera statistical test, with the null hypothesis that the residuals follow a normal distribution.
3. Meeting this criteria, the RMSE after walk-forward validation may be compared to the RMSE of a naive forecast, which lets us know if the model outperforms and thus can be trusted to forecast the future periods.
## Phase 3: Everything and the kitchen sink
 
I spent a lot of time constructing a pipeline for the ARIMA forecasts by writing a giant mess of spaghetti code to read in files, do feature engineering (generating lags manually, etc), iterate on arima best model search, messing with hyperparameters for pmdarima, and even generating a very nicely-formatted Excel report that included metrics extracted from the ARIMA summary and nice Plotly Charts of Validation Testing, Forecasting Results and Confidence Intervals.
 
This was hands-down the most painful part of the journey, during which I spent months writing probably unnecessary code, reading documentation, debugging errors for hours and days on end. The random nature of forecast quality in the ARIMA models led me to go down many rabbit holes of optimization, supplementary models whose algorithms I barely understood, and whose errors I spent weeks trying to solve.
 
All this was compounded by the fact that I did not stick only to ARIMA models, but began to experiment with many variations of ARIMA as well as other models. SARIMA, SARIMAX, VARMAX, ARMA-GARCH, the random forest and gradient-boosting tree models and even the Convolutional Neural Networks that are used for Computer Vision. I hand-implemented bootstrapping for confidence intervals, did parallel computing. I truly put myself through the wringer here.
 
The pipeline was a collection of 2000-line scripts full of duplicate code, uncalled helper functions, all written painfully by hand over months. The scripts refreshed data, passed in configs, did feature engineering, trained models, tested models, with convoluted if-statement routing depending on models, did evaluations, did head-to-head comparisons, and forecasted all in the collection of scripts that was a nightmare to debug. Debugging occupied late nights until 10 and 11pm. This is what I learned from this period.
 
1. While plain ARIMA models a series on its own past values and errors, SARIMA adds seasonal terms for repeating yearly patterns. SARIMAX and ARIMAX add exogenous variables — outside drivers like oil or the exchange rate — on top of the series' own dynamics. ARMA-GARCH was a hail mary I read about and wrote to model the variance of the errors over time, to capture the volatility clustering that was blowing up my confidence intervals. I barely knew why I was doing it and it amounted to nothing.
2. The tree-based models, random forests and gradient-boost, work by splitting the data on feature values — each split sends the data down one branch or another depending on a threshold, so the tree maps out many different scenarios. A prediction is made by following the splits down to a leaf node, where the outcomes for that scenario are averaged. A random forest builds many such trees on different samples and averages them; gradient boosting builds trees in sequence, each one correcting the last one's errors. To forecast forward, each new period's feature values get run through the trees to see which leaf they land in.
3. A VAR (vector autoregression) treats all the variables as endogenous — every variable and its lags move together, each one modelled as a function of the past values of all of them, rather than designating one target and some inputs. On top of a fitted VAR you can do two things: an impulse response function traces how a shock to one variable propagates through the system over time (how a shock to the exchange rate, say, feeds into inflation over the following periods), and a forecast error variance decomposition (FEVD) breaks down what portion of the forecast uncertainty in one variable is attributable to shocks from each of the variables in the system.
One thing that cut across both the VAR models and the tree-based models: to forecast forward, you have to project the exogenous variables into the future first — the model needs values for its inputs over the forecast horizon before it can produce a forecast of the target. The same is true of SARIMAX and the other models with exogenous terms. This turned out to be a recurring headache and a real design constraint on the whole pipeline.
 
## Phase 4: Refactoring the Spaghetti: Object-Oriented Programming, Modularization and Separation of Concerns

I took a step back from the forecasting project for a year while I worked on other projects. While we had a forecasting capability on paper, it existed in a mess of scripts and notebooks such that using the capability was always a weeks-long project that involved chasing edge cases, debugging anew etc. I decided it was time to turn what i had into a reliable product. 

The first thing I decided was that the grab-bag of models had to go. To make the tool robust, we needed to focus on the two reliable models, the ARIMA as well as the Random Forest Model. I spent two months refactoring the models into Object Oriented Architecture: 
* 
 
## Phase 5: Delegating to an open-source library (Darts)
 
## Phase 6: The Methodological Pivot: Explaining instead of Predicting
 




















